"""HTML pages and form handlers."""
from __future__ import annotations

import hashlib
import json
import logging
import shutil
import threading
import uuid
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, JSONResponse, Response
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from coeus import feeds, notify, report
from coeus import settings_store as ss
from coeus.actions.engine import ACTION_TYPES, EVENT_TYPES
from coeus.db import get_db
from coeus import updates
from coeus.jobs import archive, keep
from coeus.models import (ActionLog, ArchiveJob, Camera, Event, FaceSample, Person, Rule, User,
                          YouTubeAccount)
from coeus.llm.providers import CATALOG
from coeus.recordings.synology import DaySummary, list_camera_folders, summarize_days
from coeus.recorder import folder_name
from coeus.security import (admin_user, authenticate, current_user, hash_password, throttle,
                            new_session_key, start_session, verify_password)
from coeus.services import rule_view
from coeus.version import version
from coeus.vision import faces as fr
from coeus.vision import onvif
from coeus.vision.stream import look
from coeus.web import routes_setup
from coeus.web.common import flash, redirect, render
from coeus.web.routes_regions import grab
from coeus.youtube import names
from coeus.youtube import uploader as yt

log = logging.getLogger(__name__)
router = APIRouter()


def rt(request: Request):
    return request.app.state.runtime


def settings_of(request: Request):
    return request.app.state.settings


def _safe_next(url: str) -> str:
    return url if url.startswith("/") and not url.startswith("//") else "/"


def lib_root(request: Request, db: Session) -> Path:
    return archive.recordings_root(db, settings_of(request))


def accounts_of(db: Session) -> list[YouTubeAccount]:
    return list(db.scalars(select(YouTubeAccount).order_by(YouTubeAccount.name)))


def visible_cameras(db: Session, user: User) -> list[Camera]:
    return [c for c in db.scalars(select(Camera).order_by(Camera.name)) if user.can_see(c.id)]


def visible_events(user: User):
    """Events of the cameras this user may see (events of deleted cameras: full access only)."""
    q = select(Event)
    if not (user.is_admin or user.all_cameras):
        q = q.where(Event.camera_id.in_(user.camera_ids or []))
    return q


def _bg(fn, *args) -> None:
    threading.Thread(target=fn, args=args, daemon=True).start()


# --- Auth ---------------------------------------------------------------------

@router.get("/login")
def login_page(request: Request, next: str = "/"):
    if routes_setup.needed():
        return redirect("/setup")
    return render(request, "login.html", next=_safe_next(next), user=None)


@router.post("/login")
def login(request: Request, username: str = Form(...), password: str = Form(...),
          next: str = Form("/"), db: Session = Depends(get_db, scope="function")):
    ip = request.client.host if request.client else "?"
    if throttle.is_locked(ip, username):
        return render(request, "login.html", next=next, user=None,
                      error="Too many failed attempts. Try again in a few minutes.")
    user = authenticate(db, username, password)
    if user is None:
        throttle.fail(ip, username)
        return render(request, "login.html", next=next, user=None,
                      error="Invalid username or password.")
    throttle.reset(ip, username)
    user.last_login_at = datetime.now(timezone.utc)
    start_session(request, user)
    return redirect(_safe_next(next))


@router.post("/logout")
def logout(request: Request):
    request.session.clear()
    return redirect("/login")


# --- Dashboard ----------------------------------------------------------------

@router.get("/system")
def dashboard(request: Request, user: User = Depends(admin_user), db: Session = Depends(get_db, scope="function")):
    request.state.user = user
    runtime = rt(request)
    cams = db.scalars(select(Camera).order_by(Camera.name)).all()
    statuses = {c.id: (runtime.monitors.get(c.id).status if runtime.monitors.get(c.id) else None)
                for c in cams}
    events = db.scalars(select(Event).order_by(Event.ts.desc()).limit(12)).all()
    job_counts = dict(db.execute(select(ArchiveJob.status, func.count())
                                 .group_by(ArchiveJob.status)).all())
    accounts = accounts_of(db)
    quotas = {a.id: archive.quota_state(db, a) for a in accounts}
    s = settings_of(request)
    disk = None
    try:
        disk = shutil.disk_usage(s.data_dir)
    except OSError:
        pass
    live = next((c for c in cams if c.monitor_enabled), None)
    return render(request, "dashboard.html", version=version(),
                  newer=updates.newer(db), cams=cams, statuses=statuses, events=events,
                  live=live,
                  job_counts=job_counts, accounts=accounts, quotas=quotas, disk=disk,
                  people=db.scalar(select(func.count()).select_from(Person)))


# --- Cameras ------------------------------------------------------------------

CAMERA_FIELDS = ("name", "recording_folder", "yt_title_template", "yt_name", "yt_prefix",
                 "yt_date_format", "face_mode")


@router.get("/cameras")
def cameras(request: Request, user: User = Depends(admin_user), db: Session = Depends(get_db, scope="function")):
    request.state.user = user
    cams = db.scalars(select(Camera).order_by(Camera.name)).all()
    runtime = rt(request)
    statuses = {c.id: (runtime.monitors.get(c.id).status if runtime.monitors.get(c.id) else None)
                for c in cams}
    return render(request, "cameras.html", cams=cams, statuses=statuses,
                  recording=recorder_states(request))


def name_defaults(db: Session) -> dict:
    return {k: ss.get(db, k) for k in ("names.prefix", "names.date_format", "names.pattern")}


def date_choices(request: Request) -> list[tuple[str, str]]:
    day = rt(request).now_local().date() - timedelta(days=1)
    return [(f, names.format_date(f, day)) for f in names.DATE_CHOICES]


@router.get("/api/title-preview")
def title_preview(request: Request, camera: str = "", camera_id: int = 0, name: str = "",
                  prefix: str = "", date_format: str = "", pattern: str = "",
                  general: bool = False, user: User = Depends(admin_user),
                  db: Session = Depends(get_db, scope="function")):
    """What a video would be called with these choices, before they are saved."""
    defaults = name_defaults(db)
    cams = list(db.scalars(select(Camera).order_by(Camera.name)))
    if general:  # the choices for every camera without its own
        defaults = {"names.prefix": prefix, "names.date_format": date_format,
                    "names.pattern": pattern}
        cam = next((c for c in cams if not (c.yt_name or c.yt_prefix or c.yt_date_format)),
                   None) or Camera(name="Front Door")
    else:
        cam = Camera(id=camera_id, name=camera.strip() or "Front Door", yt_name=name,
                     yt_prefix=prefix, yt_date_format=date_format, yt_title_template=pattern)
    style = names.style_of(cam, defaults)
    wrong = names.problem(style)
    if wrong:
        return {"ok": False, "problem": wrong}
    day = rt(request).now_local().date() - timedelta(days=1)
    title, added = names.title(style, names.Video(cam.name, day, 1, 2, "00:00", "11:50"),
                               [(names.style_of(c, defaults), c.name) for c in cams
                                if c.id != cam.id and c.name != cam.name])
    return {"ok": True, "title": title, "added": added, "length": len(title)}


@router.get("/cameras/new")
@router.get("/cameras/{cam_id}/edit")
def camera_form(request: Request, cam_id: int | None = None, folder: str = "", source: str = "",
                user: User = Depends(admin_user), db: Session = Depends(get_db, scope="function")):
    request.state.user = user
    cam = db.get(Camera, cam_id) if cam_id else Camera(name=folder, recording_folder=folder,
                                                       face_mode="local",
                                                       detect_fps=5.0, cooldown_s=30,
                                                       onvif_port=80, rotate=0, feed=(
                                                           "onvif" if source == "coeus"
                                                           else "rtsp"), source=(
                                                           "coeus" if source == "coeus"
                                                           else "folder"))
    if cam is None:
        raise HTTPException(404)
    folders = list_camera_folders(lib_root(request, db))
    defaults = name_defaults(db)
    return render(request, "camera_form.html", cam=cam, folders=folders,
                  accounts=accounts_of(db), names=defaults, date_choices=date_choices(request),
                  own_pattern="" if cam.yt_title_template == names.DEFAULT_PATTERN
                  else cam.yt_title_template or "", keep_days=ss.get(db, "recorder.keep_days"),
                  keep_rule=ss.get(db, "recorder.delete_rule"),
                  upload_hours=keep.upload_hours(db, db.get(YouTubeAccount, cam.yt_account_id)
                                                 if cam.yt_account_id else None),
                  max_gb=ss.get(db, "recorder.max_gb"))


@router.post("/cameras/save")
async def camera_save(request: Request, user: User = Depends(admin_user),
                      db: Session = Depends(get_db, scope="function")):
    form = await request.form()
    cam_id = form.get("id")
    cam = db.get(Camera, int(cam_id)) if cam_id else Camera()
    if cam is None:
        raise HTTPException(404)
    back = f"/cameras/{cam_id}/edit" if cam_id else "/cameras/new"
    if not str(form.get("name") or "").strip():
        flash(request, "Name is required", "error")
        return redirect(back)
    shows = (cam.source, cam.recording_folder,
             feeds.identity(cam) if cam.source == "coeus" else "")
    try:
        steps: list[str] = []
        feed, unanswered = await _feed_from_form(cam, form, steps)
    except onvif.OnvifError as err:
        flash(request, str(err), "error")
        return redirect(back)
    for f, value in feed.items():
        setattr(cam, f, value)
    for f in CAMERA_FIELDS:
        setattr(cam, f, str(form.get(f, "")).strip())
    turn = str(form.get("rotate") or "0")
    cam.rotate = int(turn) if turn in ("90", "180", "270") else 0
    cam.source = "coeus" if form.get("source") in ("coeus", "upload") else "folder"
    cam.upload_only = form.get("source") == "upload"
    cam.detect_fps = max(0.5, min(15.0, float(form.get("detect_fps") or 5)))
    cam.cooldown_s = max(0, int(form.get("cooldown_s") or 30))
    cam.monitor_enabled = form.get("monitor_enabled") == "on"
    cam.archive_enabled = form.get("archive_enabled") == "on" or cam.upload_only
    acct_id = str(form.get("yt_account_id") or "")
    cam.yt_account_id = int(acct_id) if acct_id.isdigit() and db.get(YouTubeAccount, int(acct_id)) \
        else None
    wrong = names.problem(names.style_of(cam, name_defaults(db)))
    if wrong:
        flash(request, f"The video title can't be used. {wrong}", "error")
        db.rollback()
        return redirect(back)
    if cam.source == "coeus":
        if cam.feed == "rtsp" and not cam.rtsp_url:
            flash(request, "To let Coeus record, enter the camera's IP address and login, or its "
                           "stream address", "error")
            db.rollback()
            return redirect(back)
        # The folder keeps its first name, so renaming a camera doesn't hide its recordings.
        own = settings_of(request).own_recordings_dir
        if not cam.recording_folder or not (own / cam.recording_folder).is_dir():
            cam.recording_folder = folder_name(cam.name)
    # This form can only make a camera private. Public needs the page that says what it means,
    # again when the camera now shows something else.
    wants_public = form.get("yt_visibility") == "public"
    if not wants_public or shows != (cam.source, cam.recording_folder,
                                     feeds.identity(cam) if cam.source == "coeus" else ""):
        cam.yt_public = False
    ask_public = wants_public and not cam.yt_public
    if not cam_id:
        db.add(cam)
    switched = ""
    if cam.monitor_enabled:
        db.flush()
        others = [c for c in db.scalars(select(Camera).where(Camera.monitor_enabled.is_(True),
                                                             Camera.id != cam.id))]
        limit = max(1, int(ss.get(db, "live.max_cameras") or 1))
        while len(others) >= limit:
            off = others.pop(0)
            off.monitor_enabled = False
            switched += f" Live watching moved from {off.name} to {cam.name} (limit: {limit})."
    problem, next_url = "", "/cameras"
    if cam.archive_enabled and not cam.recording_folder:
        cam.archive_enabled, problem = False, "Choose a recording folder to archive this camera."
    elif cam.archive_enabled and cam.yt_account_id is None:
        cam.archive_enabled = False
        if not accounts_of(db):
            problem = ("Saved, but archiving stays off: there is no YouTube account yet. "
                       "Add one now; you'll come back to this camera afterwards.")
        else:
            problem = "Saved, but archiving stays off: choose which YouTube account to upload to."
        if cam.upload_only:
            problem += " Coeus starts recording this camera once it has one."
    db.flush()
    if problem:
        next_url = (f"/youtube/new?next=/cameras/{cam.id}/edit" if not accounts_of(db)
                    and "no YouTube account" in problem else f"/cameras/{cam.id}/edit")
    elif ask_public:
        next_url = f"/cameras/{cam.id}/public"
    db.commit()
    rt(request).feeds.forget(cam.id)
    rt(request).feeds.steps[cam.id] = steps
    rt(request).sync_monitors()
    said = (problem or f"Saved camera {cam.name}.") + (
        " Its videos stay private." if ask_public and problem else "") + switched
    if unanswered:
        said += f" Its streams aren't known yet. {unanswered}" + (
            "" if cam.onvif_error.startswith("login:") else " Coeus asks again by itself.")
        next_url = next_url if problem or ask_public else f"/cameras/{cam.id}/edit"
    flash(request, said, "error" if problem or unanswered else "ok",
          onvif_report(db, unanswered, steps, cam.onvif_password) if unanswered else "")
    return redirect(next_url)


def onvif_report(db: Session, error: str, steps: list[str], password: str = "") -> str:
    return report.build("Asking a camera for its streams (ONVIF)", error, steps,
                        [*report.known_secrets(db), password])


@router.get("/api/cameras/{cam_id}/report")
def camera_report(request: Request, cam_id: int, user: User = Depends(admin_user),
                  db: Session = Depends(get_db, scope="function")):
    """What happened when Coeus last asked this camera for its streams."""
    cam = db.get(Camera, cam_id)
    if cam is None:
        raise HTTPException(404)
    error = cam.onvif_error.partition(": ")[2] or "None at the moment"
    return {"error": error, "report": onvif_report(
        db, error, rt(request).feeds.steps.get(cam_id) or [
            "Not asked since Coeus started. Press \"Connect and show a picture\" to ask now."])}


def _saved_password(cam: Camera | None, host: str, user: str) -> str:
    """The camera's saved password, only for the same address and username: it must not be
    possible to send it to another device."""
    same = cam is not None and (cam.onvif_host, cam.onvif_user) == (host, user)
    return cam.onvif_password or "" if same else ""


async def _feed_from_form(cam: Camera, form, steps: list[str]) -> tuple[dict, str]:
    """(the camera's columns about its streams, what went wrong when asking the camera)."""
    out = {f: str(form.get(f) or "").strip() for f in ("onvif_host", "onvif_user",
                                                       "onvif_source")}
    port = str(form.get("onvif_port") or "")
    out["onvif_port"] = int(port) if port.isdigit() else 80
    wants = form.get("feed") == "onvif" and out["onvif_host"]
    if wants:
        out["onvif_host"], out["onvif_port"] = onvif.tidy_host(out["onvif_host"],
                                                               out["onvif_port"])
    typed = str(form.get("onvif_password") or "")
    out["onvif_password"] = typed or _saved_password(cam, out["onvif_host"], out["onvif_user"])
    if not wants:
        return {**out, "feed": "rtsp", "onvif_error": "",
                "rtsp_url": str(form.get("rtsp_url") or "").strip(),
                "sub_rtsp_url": str(form.get("sub_rtsp_url") or "").strip()}, ""
    if cam.onvif_password and not out["onvif_password"] and out["onvif_user"]:
        raise onvif.OnvifError("login", "Not saved: type the camera's password again, because its "
                                        "address or username is new.")
    new = Camera(feed="onvif", rtsp_url=cam.rtsp_url or "", sub_rtsp_url=cam.sub_rtsp_url or "",
                 onvif_error="", **out)
    changed = any(getattr(cam, k) != v for k, v in {**out, "feed": "onvif"}.items())
    unanswered = ""
    if changed or cam.onvif_error or not cam.rtsp_url:
        unanswered = await run_in_threadpool(feeds.fill_in, new, steps)
        if unanswered and feeds.identity(new) != feeds.identity(cam):
            new.rtsp_url = new.sub_rtsp_url = ""  # they belong to what was here before
    return {k: getattr(new, k) for k in (*out, "feed", "onvif_error", "rtsp_url",
                                         "sub_rtsp_url")}, unanswered


@router.get("/cameras/{cam_id}/public")
def camera_public(request: Request, cam_id: int, user: User = Depends(admin_user),
                  db: Session = Depends(get_db, scope="function")):
    """Says what public means before a camera's uploads become public."""
    request.state.user = user
    cam = db.get(Camera, cam_id)
    if cam is None:
        raise HTTPException(404)
    if cam.yt_public:
        return redirect(f"/cameras/{cam_id}/edit")
    waiting = db.scalar(select(func.count()).select_from(ArchiveJob).where(
        ArchiveJob.camera_folder == cam.recording_folder,
        ArchiveJob.status.in_(("pending", "merging", "merged", "failed")))) \
        if cam.recording_folder else 0
    return render(request, "camera_public.html", cam=cam, waiting=waiting)


@router.post("/cameras/{cam_id}/public")
def camera_make_public(request: Request, cam_id: int, sure: str = Form(""),
                       user: User = Depends(admin_user),
                       db: Session = Depends(get_db, scope="function")):
    cam = db.get(Camera, cam_id)
    if cam is None:
        raise HTTPException(404)
    if sure != "on":
        flash(request, "Tick the box to make this camera public.", "error")
        return redirect(f"/cameras/{cam_id}/public")
    cam.yt_public = True
    db.commit()
    log.info("%s made new uploads of %s public", user.username, cam.name)
    flash(request, f"New uploads of {cam.name} are public from now on.")
    return redirect("/recordings")


@router.post("/cameras/{cam_id}/delete")
def camera_delete(request: Request, cam_id: int, user: User = Depends(admin_user),
                  db: Session = Depends(get_db, scope="function")):
    cam = db.get(Camera, cam_id)
    if cam:
        db.delete(cam)
        db.flush()
        rt(request).sync_monitors()
        flash(request, f"Deleted camera {cam.name}")
    return redirect("/cameras")


@router.post("/cameras/onvif-probe")
def onvif_probe(request: Request, host: str = Form(""), port: int = Form(80),
                username: str = Form(""), password: str = Form(""), source: str = Form(""),
                camera_id: str = Form(""), user: User = Depends(admin_user),
                db: Session = Depends(get_db, scope="function")):
    """Try a camera's ONVIF login before saving it: its streams and a picture."""
    username = username.strip()
    try:
        host, port = onvif.tidy_host(host, port)
        cam = db.get(Camera, int(camera_id)) if camera_id.isdigit() else None
        if not password:
            password = _saved_password(cam, host, username)
            if cam and cam.onvif_password and username and not password:
                raise onvif.OnvifError("login", "Type the camera's password again, because its "
                                                "address or username is new.")
        db.commit()  # don't hold the database while waiting for the camera
        answer = onvif.ask(host, port, username, password)
    except onvif.OnvifError as err:
        return {"ok": False, "kind": err.kind, "error": str(err),
                "report": onvif_report(db, str(err), err.steps, password)}
    main, small = answer.streams(source)
    size = lambda p: {"width": p.width, "height": p.height} if p else None  # noqa: E731
    seen, steps = None, list(answer.steps)
    for p in filter(None, (main, small)):
        seen = look(p.uri, settings_of(request).ffmpeg)
        steps.append(f"A picture from {p.name}: " + ("came" if seen.jpeg else
                                                     f"none. ffmpeg said: {seen.said}"))
        if seen.jpeg:
            break
    trouble = "" if seen.jpeg else f"The camera named its streams, but no picture came. {seen.problem}"
    names_of = {s: answer.streams(s)[0] for s in answer.sources}
    return {"ok": True, "port": answer.port, "main": size(main), "small": size(small),
            "source": main.source, "sources": [{"token": s, "name": p.name, **size(p)}
                                               for s, p in names_of.items()],
            "preview": preview_of(seen.jpeg) if seen.jpeg else "", "error": trouble,
            "report": onvif_report(db, trouble, steps, password) if trouble else ""}


def preview_of(jpeg: bytes, width: int = 640) -> str:
    """A small picture to put straight into the page."""
    import base64
    import cv2
    frame = fr.decode_image(jpeg)
    if frame is not None and frame.shape[1] > width:
        h, w = frame.shape[:2]
        jpeg = cv2.imencode(".jpg", cv2.resize(frame, (width, int(width * h / w))))[1].tobytes()
    return "data:image/jpeg;base64," + base64.b64encode(jpeg).decode()


@router.post("/cameras/test-stream")
def camera_test_stream(request: Request, url: str = Form(...), user: User = Depends(admin_user),
                       db: Session = Depends(get_db, scope="function")):
    url = url.strip()
    if not url.lower().startswith(("rtsp://", "rtsps://", "http://", "https://")):
        return {"ok": False, "error": "The address has to start with rtsp://"}
    seen = look(url, settings_of(request).ffmpeg)
    frame = fr.decode_image(seen.jpeg) if seen.jpeg else None
    if frame is None:
        error = seen.problem or "The picture can't be read."
        password = report.in_address(url)
        return {"ok": False, "error": error, "report": report.build(
            "Testing a stream address", error,
            [f"Opened {url}", f"ffmpeg said: {seen.said or 'nothing'}"],
            [*report.known_secrets(db), *password])}
    return {"ok": True, "width": frame.shape[1], "height": frame.shape[0], "fps": seen.fps,
            "preview": preview_of(seen.jpeg)}


@router.get("/cameras/{cam_id}/snapshot.jpg")
def camera_snapshot(request: Request, cam_id: int, user: User = Depends(current_user),
                    db: Session = Depends(get_db, scope="function")):
    if not user.can_see(cam_id):
        raise HTTPException(404)
    mon = rt(request).monitors.get(cam_id)
    data = mon.latest_jpeg() if mon else None
    if data is None:
        cam = db.get(Camera, cam_id)
        url = (cam.rtsp_url or cam.sub_rtsp_url) if cam else ""
        if url:
            data = grab(url, settings_of(request).ffmpeg)
    if data is None:
        raise HTTPException(404, "No snapshot available")
    return Response(data, media_type="image/jpeg", headers={"Cache-Control": "no-store"})


# --- Recordings & archive jobs ----------------------------------------------------

@router.get("/recordings")
def recordings(request: Request, user: User = Depends(admin_user), db: Session = Depends(get_db, scope="function")):
    request.state.user = user
    root = lib_root(request, db)
    own = [c.recording_folder for c in db.scalars(select(Camera).where(
        Camera.source == "coeus").order_by(Camera.name)) if c.recording_folder]
    folders = own + [f for f in list_camera_folders(root) if f not in own]
    linked = {c.recording_folder: c for c in db.scalars(select(Camera))
              if c.recording_folder}
    return render(request, "recordings.html", folders=folders, linked=linked, root=root,
                  space=keep.space(db, settings_of(request)), recording=recorder_states(request),
                  root_rel=ss.get(db, "library.root") or "", accounts=accounts_of(db))


def recorder_states(request: Request) -> dict[int, str]:
    """{camera id: what is wrong, or "" while it records} for cameras that Coeus records."""
    return {cid: "" if r.ok_since and not r.error else r.error or "starting"
            for cid, r in rt(request).recorders.recorders.items()}


def own_folder(db: Session, folder: str) -> Camera | None:
    return db.scalar(select(Camera).where(Camera.recording_folder == folder,
                                          Camera.source == "coeus"))


@router.post("/recordings/{folder}/add")
def recording_add_camera(request: Request, folder: str, yt_account_id: str = Form(""),
                         user: User = Depends(admin_user),
                         db: Session = Depends(get_db, scope="function")):
    if folder not in list_camera_folders(lib_root(request, db)):
        raise HTTPException(404)
    if db.scalar(select(Camera).where(Camera.recording_folder == folder)):
        flash(request, f"“{folder}” already has a camera", "error")
        return redirect("/recordings")
    acct = db.get(YouTubeAccount, int(yt_account_id)) if yt_account_id.isdigit() else None
    name = folder
    if db.scalar(select(Camera).where(Camera.name == name)):
        name = f"{folder} (recordings)"
    db.add(Camera(name=name, recording_folder=folder, archive_enabled=acct is not None,
                  yt_account_id=acct.id if acct else None))
    flash(request, f"{name} is on the wall now" + (
        f" and backed up every night to {acct.name}" if acct else "") + (
        "" if acct is None or acct.connected else ", once that account is connected") + ".")
    return redirect("/recordings")


@router.get("/recordings/{folder}")
def recording_days(request: Request, folder: str, user: User = Depends(admin_user),
                   db: Session = Depends(get_db, scope="function")):
    request.state.user = user
    root = archive.root_for(db, settings_of(request), folder)
    cam = own_folder(db, folder)
    if folder not in list_camera_folders(root) and cam is None:
        raise HTTPException(404)
    days = summarize_days(root, folder,
                          settle_seconds=float(ss.get(db, "archive.settle_minutes")) * 60)
    jobs = db.scalars(select(ArchiveJob).where(ArchiveJob.camera_folder == folder)).all()
    by_day: dict[str, list[ArchiveJob]] = {}
    for j in jobs:
        by_day.setdefault(j.day, []).append(j)
    if cam is not None:  # days whose recordings are gone, but that are on YouTube or queued
        here = {d.day.isoformat() for d in days}
        days += [DaySummary(date.fromisoformat(d)) for d in by_day if d not in here]
        days.sort(key=lambda d: d.day, reverse=True)
    return render(request, "recording_days.html", folder=folder, days=days, jobs=by_day,
                  straight=cam is not None and cam.upload_only)


@router.post("/recordings/{folder}/{day}/archive")
def archive_day(request: Request, folder: str, day: str, replan: str = Form(""),
                user: User = Depends(admin_user), db: Session = Depends(get_db, scope="function")):
    s = settings_of(request)
    if folder not in list_camera_folders(archive.root_for(db, s, folder)) \
            and own_folder(db, folder) is None:
        raise HTTPException(404)
    cam = db.scalar(select(Camera).where(Camera.recording_folder == folder))
    if cam is None or cam.yt_account_id is None:
        flash(request, f"Choose a YouTube account for “{folder}” first", "error")
        return redirect("/recordings")
    if cam.upload_only:
        _bg(keep.cycle, s)
        flash(request, "This camera is uploaded in parts by itself, soon after each part ends.")
        return redirect("/jobs")
    try:
        d = date.fromisoformat(day)
        if d >= rt(request).now_local().date():
            raise ValueError("That day isn't over yet. It is uploaded after midnight, all of it.")
        jobs = archive.plan_day(db, s, folder, d, replace=bool(replan))
    except ValueError as err:
        flash(request, str(err), "error")
        return redirect(f"/recordings/{folder}")
    db.commit()
    _bg(archive.run_worker, s)
    flash(request, f"Queued {len(jobs)} part(s) for {folder} {day}")
    return redirect("/jobs")


def _queue_state(jobs: list[ArchiveJob]) -> str:
    """Changes whenever a row of the queue would look different, progress aside."""
    seen = "|".join(f"{j.id},{j.status},{j.failures},{j.confirmed},{j.cleaned},{j.error}"
                    for j in jobs)
    return hashlib.sha256(seen.encode()).hexdigest()[:16]


@router.get("/api/jobs")
def jobs_progress(user: User = Depends(admin_user),
                  db: Session = Depends(get_db, scope="function")):
    """Asked every few seconds by an open queue page."""
    jobs = db.scalars(select(ArchiveJob).order_by(ArchiveJob.day.desc(), ArchiveJob.camera_folder,
                                                  ArchiveJob.part).limit(300)).all()
    return {"state": _queue_state(jobs), "progress": dict(archive.PROGRESS)}


@router.post("/jobs/retry-failed")
def jobs_retry(request: Request, user: User = Depends(admin_user),
               db: Session = Depends(get_db, scope="function")):
    again = [j for j in db.scalars(select(ArchiveJob).where(
        ArchiveJob.status.in_(("failed", "pending", "merged"))))
        if j.status == "failed" or j.failures]
    for job in again:
        _again(job)
    db.commit()
    if again:
        _bg(archive.run_worker, settings_of(request))
    flash(request, f"Trying {len(again)} again." if again else "Nothing has failed.")
    return redirect("/jobs")


def _again(job: ArchiveJob) -> None:
    joined = job.output_path and Path(job.output_path).exists()
    job.status = "merged" if joined else "pending"
    job.error, job.failures, job.yt_failures, job.next_try_at = "", 0, 0, None


@router.get("/jobs")
def jobs_page(request: Request, user: User = Depends(admin_user), db: Session = Depends(get_db, scope="function")):
    request.state.user = user
    jobs = db.scalars(select(ArchiveJob).order_by(ArchiveJob.day.desc(), ArchiveJob.camera_folder,
                                                  ArchiveJob.part).limit(300)).all()
    accounts = accounts_of(db)
    public = {f for f in {j.camera_folder for j in jobs} if archive.is_public(db, f)}
    return render(request, "jobs.html", jobs=jobs, accounts=accounts, public=public,
                  progress=dict(archive.PROGRESS), state=_queue_state(jobs),
                  tries=archive.max_tries(db),
                  quotas={a.id: archive.quota_state(db, a) for a in accounts})


@router.get("/api/jobs/{job_id}/report")
def job_report(request: Request, job_id: int, user: User = Depends(admin_user),
               db: Session = Depends(get_db, scope="function")):
    job = db.get(ArchiveJob, job_id)
    if job is None:
        raise HTTPException(404)
    error = job.error or "None"
    facts = [f"State: {job.status}, {job.failures or 0} failed tries of {archive.max_tries(db)}, "
             f"started {job.attempts or 0} times",
             f"Part {job.part} of {job.parts} of {job.day}: {len(job.segments or [])} files, "
             f"{(job.duration_s or 0) / 3600:.1f} hours, picture {job.picture or 'not known yet'}"]
    if job.skipped:
        facts.append(f"{len(job.skipped)} files couldn't be read")
    if job.video_id:
        facts.append(f"YouTube has it: {'yes' if job.confirmed == 'yes' else 'not confirmed'}")
    _, acct = archive._job_account(db, job)
    if acct and acct.auth_error:
        facts.append(f"The YouTube account needs a new sign-in: {acct.auth_error}")
    return {"error": error, "report": report.build("Backing up to YouTube", error, facts,
                                                   report.known_secrets(db))}


@router.post("/jobs/{job_id}/retry")
def job_retry(request: Request, job_id: int, user: User = Depends(admin_user),
              db: Session = Depends(get_db, scope="function")):
    job = db.get(ArchiveJob, job_id)
    if job and job.status in ("failed", "cancelled", "merged", "pending"):
        _again(job)
        db.commit()
        _bg(archive.run_worker, settings_of(request))
    return redirect("/jobs")


@router.post("/jobs/{job_id}/cancel")
def job_cancel(request: Request, job_id: int, user: User = Depends(admin_user),
               db: Session = Depends(get_db, scope="function")):
    job = db.get(ArchiveJob, job_id)
    if job and job.status in ("pending", "merged", "failed"):
        archive.cancel_job(db, job)
        flash(request, f"Cancelled the backup of {job.camera_folder}, {job.day}.")
    return redirect("/jobs")


@router.post("/jobs/run")
def jobs_run(request: Request, user: User = Depends(admin_user)):
    _bg(archive.run_worker, settings_of(request))
    flash(request, "Uploading what is waiting. Reload this page to see how it goes.")
    return redirect("/jobs")


# --- People -------------------------------------------------------------------

@router.get("/persons")
def persons(request: Request, user: User = Depends(admin_user), db: Session = Depends(get_db, scope="function")):
    request.state.user = user
    people = db.scalars(select(Person).order_by(Person.name)).all()
    return render(request, "persons.html", people=people)


@router.post("/persons")
def person_create(request: Request, name: str = Form(...), notes: str = Form(""),
                  user: User = Depends(admin_user), db: Session = Depends(get_db, scope="function")):
    name = name.strip()
    if not name or db.scalar(select(Person).where(Person.name == name)):
        flash(request, "Name is empty or already exists", "error")
        return redirect("/persons")
    p = Person(name=name, notes=notes)
    db.add(p)
    db.flush()
    return redirect(f"/persons/{p.id}")


@router.get("/persons/{pid}")
def person_page(request: Request, pid: int, user: User = Depends(admin_user),
                db: Session = Depends(get_db, scope="function")):
    request.state.user = user
    p = db.get(Person, pid)
    if p is None:
        raise HTTPException(404)
    return render(request, "person.html", person=p)


@router.post("/persons/{pid}/samples")
async def person_add_samples(request: Request, pid: int, files: list[UploadFile] = File(...),
                             user: User = Depends(admin_user), db: Session = Depends(get_db, scope="function")):
    p = db.get(Person, pid)
    if p is None:
        raise HTTPException(404)
    runtime = rt(request)
    backend = runtime.face_backend()
    out_dir = settings_of(request).media_dir / "faces" / str(pid)
    out_dir.mkdir(parents=True, exist_ok=True)
    added, errors = 0, []
    for f in files:
        data = await f.read()
        if len(data) > 15 * 1024 * 1024:
            errors.append(f"{f.filename}: larger than 15 MB")
            continue
        img = fr.decode_image(data)
        if img is None:
            errors.append(f"{f.filename}: not an image")
            continue
        try:
            emb = fr.enroll_embedding(backend, img)
            faces = backend.detect(img)
            faces.sort(key=lambda x: x.bbox[2] * x.bbox[3], reverse=True)
        except Exception as err:  # noqa: BLE001
            errors.append(f"{f.filename}: {err}")
            continue
        import cv2
        path = out_dir / f"{uuid.uuid4().hex}.jpg"
        cv2.imwrite(str(path), fr.crop(img, faces[0].bbox, pad=0.35))
        db.add(FaceSample(person_id=pid, image_path=str(path), backend=backend.name,
                          embedding=emb.astype("float32").tobytes()))
        added += 1
    db.commit()
    runtime.reload_gallery()
    msg = f"Added {added} face sample(s)."
    if errors:
        msg += " Problems: " + "; ".join(errors)
    flash(request, msg, "error" if errors and not added else "ok")
    return redirect(f"/persons/{pid}")


@router.post("/persons/{pid}/samples/{sid}/delete")
def sample_delete(request: Request, pid: int, sid: int, user: User = Depends(admin_user),
                  db: Session = Depends(get_db, scope="function")):
    s = db.get(FaceSample, sid)
    if s and s.person_id == pid:
        Path(s.image_path).unlink(missing_ok=True)
        db.delete(s)
        db.commit()
        rt(request).reload_gallery()
    return redirect(f"/persons/{pid}")


@router.post("/persons/{pid}/delete")
def person_delete(request: Request, pid: int, user: User = Depends(admin_user),
                  db: Session = Depends(get_db, scope="function")):
    p = db.get(Person, pid)
    if p:
        for s in p.samples:
            Path(s.image_path).unlink(missing_ok=True)
        db.delete(p)
        db.commit()
        rt(request).reload_gallery()
        flash(request, f"Deleted {p.name} and their face samples")
    return redirect("/persons")


@router.get("/media/faces/{sid}")
def face_image(sid: int, user: User = Depends(admin_user), db: Session = Depends(get_db, scope="function")):
    s = db.get(FaceSample, sid)
    if s is None or not Path(s.image_path).exists():
        raise HTTPException(404)
    return FileResponse(s.image_path, media_type="image/jpeg")


# --- Rules --------------------------------------------------------------------

NEW_ALERT_ACTION = {"type": "webhook", "method": "POST", "url": ""}


@router.get("/rules/new")
@router.get("/rules/{rid}/edit")
def rule_form(request: Request, rid: int | None = None, user: User = Depends(admin_user),
              db: Session = Depends(get_db, scope="function")):
    request.state.user = user
    rule = db.get(Rule, rid) if rid else Rule(name="", enabled=True, event_types=["face_known"],
                                              camera_ids=[], zone_names=[], person_ids=[],
                                              days=[], cooldown_s=60, time_start="", time_end="",
                                              actions=[dict(NEW_ALERT_ACTION)])
    if rule is None:
        raise HTTPException(404)
    cams = db.scalars(select(Camera).order_by(Camera.name)).all()
    zone_names = sorted({z.name for c in cams for z in c.zones if z.kind != "exclude"}
                        | set(rule.zone_names or []))
    return render(request, "rule_form.html", rule=rule, cams=cams, zone_names=zone_names,
                  people=db.scalars(select(Person).order_by(Person.name)).all(),
                  event_types=EVENT_TYPES, action_types=ACTION_TYPES,
                  data={"actions": rule.actions or []})


@router.post("/rules/save")
async def rule_save(request: Request, user: User = Depends(admin_user),
                    db: Session = Depends(get_db, scope="function")):
    form = await request.form()
    rid = form.get("id")
    rule = db.get(Rule, int(rid)) if rid else Rule()
    if rule is None:
        raise HTTPException(404)
    try:
        actions = json.loads(str(form.get("actions") or "[]"))
        if not isinstance(actions, list) or not all(isinstance(a, dict) for a in actions):
            raise ValueError("actions must be a JSON list of objects")
    except ValueError as err:
        flash(request, f"Not saved. The actions could not be read: {err}", "error")
        return redirect(f"/rules/{rid}/edit" if rid else "/rules/new")
    rule.name = str(form.get("name") or "Rule").strip()[:128]
    rule.enabled = form.get("enabled") == "on"
    rule.event_types = [t for t in form.getlist("event_types") if t in EVENT_TYPES]
    rule.camera_ids = [int(x) for x in form.getlist("camera_ids")]
    rule.zone_names = [str(x) for x in form.getlist("zone_names")]
    rule.person_ids = [int(x) for x in form.getlist("person_ids")]
    rule.days = [int(x) for x in form.getlist("days")]
    rule.time_start = str(form.get("time_start") or "")
    rule.time_end = str(form.get("time_end") or "")
    rule.cooldown_s = max(0, int(form.get("cooldown_s") or 0))
    rule.actions = actions
    if not rid:
        db.add(rule)
    db.flush()
    flash(request, f"Saved alert {rule.name}.")
    return redirect("/automations")


@router.post("/rules/{rid}/delete")
def rule_delete(request: Request, rid: int, user: User = Depends(admin_user),
                db: Session = Depends(get_db, scope="function")):
    r = db.get(Rule, rid)
    if r:
        db.delete(r)
    return redirect("/automations")


@router.post("/rules/{rid}/test")
def rule_test(request: Request, rid: int, user: User = Depends(admin_user),
              db: Session = Depends(get_db, scope="function")):
    r = db.get(Rule, rid)
    if r is None:
        raise HTTPException(404)
    runtime = rt(request)
    ev = Event(ts=datetime.now(timezone.utc), camera_name="Test camera", zone="test",
               type=(r.event_types or ["face_known"])[0], person_name="Test Person",
               confidence=0.99, extra={"test": True})
    db.add(ev)
    db.commit()
    ctx = runtime.event_context(ev.id)
    results = runtime.actions.run_rule(rule_view(r), ctx)
    msg = "; ".join(f"{'OK' if x.ok else 'FAIL'}: {x.detail[:150]}" for x in results) or "no actions"
    flash(request, f"Test of '{r.name}': {msg}", "ok" if all(x.ok for x in results) else "error")
    return redirect("/automations")


# --- Events -------------------------------------------------------------------

@router.get("/events")
def events(request: Request, camera: str = "", person: str = "",
           type: str = "", day: str = "", page: int = 1,
           user: User = Depends(current_user), db: Session = Depends(get_db, scope="function")):
    request.state.user = user
    # The filter form sends the empty choices too.
    camera, person = (int(x) if x.isdigit() else None for x in (camera, person))
    q = visible_events(user)
    if camera:
        q = q.where(Event.camera_id == camera)
    if person:
        q = q.where(Event.person_id == person)
    if type:
        q = q.where(Event.type == type)
    if day:
        try:
            d = date.fromisoformat(day)
            tz = rt(request).tz
            start = datetime.combine(d, datetime.min.time(), tzinfo=tz).astimezone(timezone.utc)
            q = q.where(Event.ts >= start, Event.ts < start + timedelta(days=1))
        except ValueError:
            pass
    per = 50
    rows = db.scalars(q.order_by(Event.ts.desc()).offset((max(1, page) - 1) * per).limit(per)).all()
    logs: dict[int, list[ActionLog]] = {}
    if rows:
        for lg in db.scalars(select(ActionLog).where(ActionLog.event_id.in_([e.id for e in rows]))):
            logs.setdefault(lg.event_id, []).append(lg)
    return render(request, "events.html", events=rows, logs=logs, page=page, per=per,
                  cams=visible_cameras(db, user),
                  people=db.scalars(select(Person).order_by(Person.name)).all(),
                  event_types=EVENT_TYPES,
                  f={"camera": camera, "person": person, "type": type, "day": day})


@router.get("/media/events/{eid}/{kind}")
def event_image(eid: int, kind: str, user: User = Depends(current_user),
                db: Session = Depends(get_db, scope="function")):
    ev = db.get(Event, eid)
    path = (ev.snapshot_path if kind == "snapshot" else ev.face_path) if ev else ""
    if not path or not user.can_see(ev.camera_id) or not Path(path).exists():
        raise HTTPException(404)
    return FileResponse(path, media_type="image/jpeg")


@router.post("/events/{eid}/delete")
def event_delete(eid: int, user: User = Depends(admin_user), db: Session = Depends(get_db, scope="function")):
    ev = db.get(Event, eid)
    if ev:
        for p in (ev.snapshot_path, ev.face_path):
            if p:
                Path(p).unlink(missing_ok=True)
        db.delete(ev)
    return redirect("/events")


# --- Settings -----------------------------------------------------------------

EDITABLE = {
    "archive.schedule_time": str, "archive.max_part_hours": float, "archive.gap_minutes": float,
    "archive.split_on_gaps": bool, "archive.keep_merged": str, "archive.settle_minutes": float,
    "youtube.category_id": str,
    "faces.threshold": float, "faces.dedupe_seconds": float,
    "llm.max_calls_per_hour": int,
    "ha.url": str, "mail.host": str, "mail.port": int, "mail.security": str, "mail.user": str,
    "mail.from": str, "mail.to": str, "events.retention_days": int, "live.max_cameras": int,
    "recorder.keep_days": int, "recorder.delete_rule": str, "recorder.upload_hours": int,
    "recorder.max_gb": float, "archive.max_tries": int, "archive.retry_minutes": int,
    "archive.retry_longer": bool, "archive.after_tries": str, "names.prefix": str,
    "names.date_format": str, "names.pattern": str, "updates.check": bool,
}
CHOICES = {"recorder.delete_rule": ("uploaded", "age", "never"),
           "recorder.upload_hours": keep.UPLOAD_HOURS, "archive.after_tries": ("keep", "stop"),
           "archive.keep_merged": ("delete", "keep")}
LIMITS = {"recorder.keep_days": (1, 3650), "recorder.max_gb": (1, 100_000),
          "archive.max_tries": (1, 20), "archive.retry_minutes": (1, 24 * 60)}
SECRET_FIELDS = ("ha.token", "mail.password")


@router.get("/settings")
def settings_page(request: Request, user: User = Depends(admin_user),
                  db: Session = Depends(get_db, scope="function")):
    request.state.user = user
    values = {k: ss.get(db, k) for k in ss.DEFAULTS}
    masked = {k: ss.mask(values.get(k)) for k in SECRET_FIELDS}
    provider, current = ss.llm_choice(values)
    ai = {name: {**(values["llm.configs"].get(name) or {}), "entry": entry}
          for name, entry in CATALOG.items()}
    if provider in ai:
        ai[provider].update(current)
    for conf in ai.values():
        conf["key_shown"] = ss.mask(conf.pop("api_key", ""))
    return render(request, "settings.html", v=values, masked=masked, ai=ai, provider=provider,
                  tz=settings_of(request).timezone, accounts=accounts_of(db),
                  version=version(), newer=updates.newer(db), hours=keep.UPLOAD_HOURS,
                  date_choices=date_choices(request), library_path=lib_root(request, db))


def _save_ai(db: Session, form) -> None:
    """Each provider keeps its own model, address and key, so switching loses nothing."""
    if "ai_provider" not in form:
        return
    before, current = ss.llm_choice({k: ss.get(db, k) for k in ss.DEFAULTS})
    configs = {**(ss.get(db, "llm.configs") or {})}
    if before in CATALOG:
        configs.setdefault(before, dict(current))
    for name in CATALOG:
        conf = dict(configs.get(name) or {})
        for field in ("model", "base_url"):
            if f"ai_{name}_{field}" in form:
                conf[field] = str(form.get(f"ai_{name}_{field}")).strip()[:300]
        key = str(form.get(f"ai_{name}_key") or "").strip()
        if form.get(f"ai_{name}_forget") == "on":
            conf["api_key"] = ""
        elif key:
            conf["api_key"] = key
        if any(conf.values()) or name in configs:
            configs[name] = conf
    chosen = str(form.get("ai_provider"))
    ss.set_(db, "llm.provider", chosen if chosen in CATALOG else "none")
    if chosen in CATALOG:
        configs.setdefault(chosen, {})
    ss.set_(db, "llm.configs", configs)


@router.post("/settings")
async def settings_save(request: Request, user: User = Depends(admin_user),
                        db: Session = Depends(get_db, scope="function")):
    form = await request.form()
    for key, typ in EDITABLE.items():
        field = key.replace(".", "__")
        if typ is bool:
            ss.set_(db, key, form.get(field) == "on")
            continue
        if field not in form:
            continue
        raw = str(form.get(field)).strip()
        try:
            value = typ(raw) if raw != "" or typ is str else ss.DEFAULTS[key]
            if key in CHOICES and value not in CHOICES[key]:
                raise ValueError(key)
            if key in LIMITS:
                value = min(max(value, LIMITS[key][0]), LIMITS[key][1])
            ss.set_(db, key, value)
        except ValueError:
            db.rollback()
            flash(request, f"Invalid value for {key}", "error")
            return redirect("/settings")
    wrong = names.problem(names.style_of(None, name_defaults(db)))
    if wrong:
        db.rollback()
        flash(request, f"The video title can't be used. {wrong}", "error")
        return redirect("/settings#names")
    _save_ai(db, form)
    for key in SECRET_FIELDS:
        field = key.replace(".", "__")
        raw = str(form.get(field) or "").strip()
        if raw == "-":
            ss.set_(db, key, "")
        elif raw:
            ss.set_(db, key, raw)
    at = str(ss.get(db, "archive.schedule_time"))
    try:
        hh, mm = (int(x) for x in at.split(":"))
        assert 0 <= hh < 24 and 0 <= mm < 60
    except (ValueError, AssertionError):
        flash(request, "Schedule time must be HH:MM", "error")
        return redirect("/settings")
    db.commit()
    sched = request.app.state.scheduler
    if sched:
        from coeus.jobs.scheduler import reschedule_daily
        reschedule_daily(sched, at)
    rt(request).invalidate_config()
    rt(request).sync_monitors()
    then = str(form.get("then") or "")
    if then in ("mail", "ai", "ha"):
        # The tests ask other servers and may take a while, so they run off the event loop.
        steps: list[str] = []
        ok, said = await run_in_threadpool(TESTS[then][1], request, steps)
        flash(request, f"Saved. {said}", "ok" if ok else "error", "" if ok or not steps else
              report.build(TESTS[then][0], said, steps, report.known_secrets(db)))
        return redirect(f"/settings#{then}")
    flash(request, "Settings saved")
    return redirect("/settings")


def _try_ha(request: Request, steps: list[str]) -> tuple[bool, str]:
    import httpx
    conf = rt(request)._config()
    if not conf["ha.url"] or not conf["ha.token"]:
        return False, "Home Assistant needs an address and a token."
    steps.append(f"Asked {conf['ha.url'].rstrip('/')}/api/")
    try:
        r = httpx.get(f"{conf['ha.url'].rstrip('/')}/api/", timeout=8,
                      headers={"Authorization": f"Bearer {conf['ha.token']}"})
    except Exception as err:  # noqa: BLE001
        steps.append(f"{type(err).__name__}: {err}")
        return False, f"Home Assistant can't be reached: {err}"
    steps.append(f"HTTP {r.status_code}: {r.text[:500]}")
    if r.status_code == 401:
        return False, "Home Assistant doesn't accept this token."
    return (True, "Home Assistant answered.") if r.status_code == 200 else (
        False, f"Home Assistant answered with an error (HTTP {r.status_code}).")


def _try_mail(request: Request, steps: list[str]) -> tuple[bool, str]:
    cfg = notify.mail_config()
    if not notify.is_configured(cfg):
        return False, "Fill in the mail server and who gets the emails."
    try:
        notify.send(cfg, "Coeus: test email", "This is a test. Failure emails will arrive here.",
                    steps)
    except Exception as err:  # noqa: BLE001
        steps.append(f"Then: {type(err).__name__}: {err}")
        return False, f"The mail server refused: {err}"
    return True, f"A test email is on its way to {cfg['to']}."


def _try_ai(request: Request, steps: list[str]) -> tuple[bool, str]:
    provider = rt(request).llm()
    if provider is None and rt(request).llm_error:
        return False, f"This AI can't be used: {rt(request).llm_error}"
    if provider is None:
        return False, "Choose an AI provider, and fill in its address and model where asked."
    import cv2
    import numpy as np
    img = np.full((240, 320, 3), 200, np.uint8)
    cv2.rectangle(img, (110, 60), (210, 200), (40, 40, 160), -1)
    ok, buf = cv2.imencode(".jpg", img)
    label = f"{CATALOG[provider.name].label} ({provider.model})"
    steps.append(f"Sent a drawn test picture to {label}"
                 + (f" at {provider.base_url}" if provider.base_url else ""))
    try:
        text = provider.describe(buf.tobytes(), "test", "test")
    except Exception as err:  # noqa: BLE001
        steps.append(f"It said: {type(err).__name__}: {err}")
        return False, f"{label} didn't work: {err}"
    return True, f"{label} looked at a test picture and said: {text[:200]}"


TESTS = {"ha": ("Testing Home Assistant", _try_ha), "mail": ("Sending a test email", _try_mail),
         "ai": ("Testing the AI", _try_ai)}


# --- Users --------------------------------------------------------------------

@router.get("/users")
def users_page(request: Request, user: User = Depends(current_user),
               db: Session = Depends(get_db, scope="function")):
    request.state.user = user
    users = db.scalars(select(User).order_by(User.username)).all() if user.is_admin else [user]
    return render(request, "users.html", users=users,
                  cams=db.scalars(select(Camera).order_by(Camera.name)).all()
                  if user.is_admin else [])


def _apply_access(target: User, form) -> None:
    """Role and camera access from the user form."""
    target.is_admin = form.get("role") == "admin"
    target.all_cameras = target.is_admin or form.get("cameras") != "some"
    target.camera_ids = [] if target.all_cameras else sorted(
        int(x) for x in form.getlist("camera_ids") if str(x).isdigit())


@router.post("/users")
async def user_create(request: Request, user: User = Depends(admin_user),
                      db: Session = Depends(get_db, scope="function")):
    form = await request.form()
    username = str(form.get("username") or "").strip()[:64]
    password = str(form.get("password") or "")
    if len(password) < 8 or not username:
        flash(request, "Username required and password must be at least 8 characters", "error")
    elif db.scalar(select(User).where(User.username == username)):
        flash(request, "User already exists", "error")
    else:
        new = User(username=username, password_hash=hash_password(password),
                   session_key=new_session_key())
        _apply_access(new, form)
        db.add(new)
        flash(request, f"Created user {username}")
    return redirect("/users")


@router.post("/users/{uid}/access")
async def user_access(request: Request, uid: int, user: User = Depends(admin_user),
                      db: Session = Depends(get_db, scope="function")):
    """Change what someone may see and do. You can't change your own role, so there is always
    at least one admin."""
    form = await request.form()
    u = db.get(User, uid)
    if u is None:
        raise HTTPException(404)
    if u.id == user.id:
        flash(request, "You can't change your own role. Ask another admin.", "error")
    else:
        _apply_access(u, form)
        flash(request, f"Saved access for {u.username}")
    return redirect("/users")


@router.post("/users/{uid}/password")
def user_reset_password(request: Request, uid: int, password: str = Form(...),
                        user: User = Depends(admin_user),
                        db: Session = Depends(get_db, scope="function")):
    u = db.get(User, uid)
    if u is None:
        raise HTTPException(404)
    if len(password) < 8:
        flash(request, "The password must be at least 8 characters", "error")
    else:
        u.password_hash, u.session_key = hash_password(password), new_session_key()
        if u.id == user.id:
            start_session(request, u)
        flash(request, f"New password set for {u.username}, who is signed out everywhere")
    return redirect("/users")


@router.post("/users/{uid}/sign-out")
def user_sign_out(request: Request, uid: int, user: User = Depends(admin_user),
                  db: Session = Depends(get_db, scope="function")):
    u = db.get(User, uid)
    if u is None:
        raise HTTPException(404)
    u.session_key = new_session_key()
    if u.id == user.id:
        start_session(request, u)
    flash(request, f"Signed {u.username} out on every {'other ' if u.id == user.id else ''}device")
    return redirect("/users")


@router.post("/users/{uid}/delete")
def user_delete(request: Request, uid: int, user: User = Depends(admin_user),
                db: Session = Depends(get_db, scope="function")):
    if uid == user.id:
        flash(request, "You cannot delete yourself", "error")
    else:
        u = db.get(User, uid)
        if u:
            db.delete(u)
    return redirect("/users")


@router.post("/users/password")
def change_password(request: Request, current: str = Form(...), new: str = Form(...),
                    user: User = Depends(current_user), db: Session = Depends(get_db, scope="function")):
    u = db.get(User, user.id)
    if not verify_password(current, u.password_hash):
        flash(request, "Current password is wrong", "error")
    elif len(new) < 8:
        flash(request, "New password must be at least 8 characters", "error")
    else:
        u.password_hash, u.session_key = hash_password(new), new_session_key()
        start_session(request, u)
        flash(request, "Password changed. Your other devices are signed out.")
    return redirect("/users")


# --- JSON status for the dashboard -------------------------------------------------

@router.get("/api/status")
def api_status(request: Request, user: User = Depends(current_user)):
    runtime = rt(request)
    return {cid: {"state": m.status.state, "error": m.status.error,
                  "fps": round(m.status.fps, 1), "last_frame_at": m.status.last_frame_at,
                  "last_event_at": m.status.last_event_at}
            for cid, m in runtime.monitors.monitors.items() if user.can_see(cid)}
