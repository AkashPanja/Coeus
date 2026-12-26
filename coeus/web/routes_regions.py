"""Regions of a camera: the full-screen editor, saving, and the picture it draws on."""
from __future__ import annotations

import subprocess

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse, Response
from sqlalchemy import select
from sqlalchemy.orm import Session

from coeus import settings_store as ss
from coeus.db import get_db
from coeus.jobs import archive
from coeus.models import Automation, Camera, Clip, Rule, User, Zone
from coeus.recordings import clips
from coeus.recordings.synology import days_on_disk
from coeus.security import admin_user
from coeus.web.common import redirect, render

router = APIRouter()
DB = Depends(get_db, scope="function")
MAX_REGIONS, MAX_CORNERS = 32, 64


def used_by(db: Session, cam: Camera) -> dict[int, list[str]]:
    """{region id: names of the automations and alerts that look at it}."""
    out: dict[int, list[str]] = {z.id: [] for z in cam.zones}
    for a in db.scalars(select(Automation).where(Automation.region_id.in_(list(out)))):
        out[a.region_id].append(a.name)
    for r in db.scalars(select(Rule)):
        if not r.camera_ids or cam.id in r.camera_ids:
            for z in cam.zones:
                if z.name in (r.zone_names or []):
                    out[z.id].append(r.name)
    return out


def regions_of(db: Session, cam: Camera) -> list[dict]:
    users = used_by(db, cam)
    return [{"id": z.id, "name": z.name, "kind": z.kind, "points": z.points,
             "min_motion_ratio": z.min_motion_ratio, "used_by": users[z.id]} for z in cam.zones]


def camera_or_404(db: Session, cam_id: int) -> Camera:
    cam = db.get(Camera, cam_id)
    if cam is None:
        raise HTTPException(404, "This camera doesn't exist any more")
    return cam


@router.get("/cameras/{cam_id}/regions")
def regions_page(request: Request, cam_id: int, user: User = Depends(admin_user),
                 db: Session = DB):
    request.state.user = user
    return render(request, "regions.html", cam=camera_or_404(db, cam_id))


@router.get("/cameras/{cam_id}/zones", include_in_schema=False)
def old_address(cam_id: int, user: User = Depends(admin_user)):
    return redirect(f"/cameras/{cam_id}/regions")


@router.get("/api/cameras/{cam_id}/regions")
def regions_get(cam_id: int, user: User = Depends(admin_user), db: Session = DB):
    cam = camera_or_404(db, cam_id)
    return {"id": cam.id, "name": cam.name, "rotate": cam.rotate or 0,
            "regions": regions_of(db, cam)}


def _clean(raw: dict) -> dict:
    """One region from the editor, checked. Raises ValueError with words for the person."""
    points = []
    for corner in raw.get("points") or []:
        x, y = float(corner[0]), float(corner[1])
        if not (x == x and y == y):  # NaN
            raise ValueError("A corner has no position")
        points.append([min(1.0, max(0.0, x)), min(1.0, max(0.0, y))])
    name = str(raw.get("name") or "").strip()[:64]
    if len(points) < 3:
        raise ValueError(f"{name or 'A region'} needs at least 3 corners")
    if len(points) > MAX_CORNERS:
        raise ValueError(f"{name or 'A region'} has more than {MAX_CORNERS} corners")
    return {"id": raw.get("id") if isinstance(raw.get("id"), int) else None, "name": name,
            "kind": "exclude" if raw.get("kind") == "exclude" else "include", "points": points,
            "min_motion_ratio": max(0.0005, min(1.0, float(raw.get("min_motion_ratio") or .01)))}


@router.post("/api/cameras/{cam_id}/regions")
async def regions_save(request: Request, cam_id: int, user: User = Depends(admin_user),
                       db: Session = DB):
    """Save the whole set. Regions keep their id, so what uses them follows a rename."""
    cam = camera_or_404(db, cam_id)
    try:
        payload = await request.json()
        wanted = [_clean(r) for r in payload["regions"]]
    except (ValueError, KeyError, TypeError, IndexError, AttributeError) as err:
        known = isinstance(err, ValueError) and "corner" in str(err)
        raise HTTPException(400, str(err) if known else "The regions couldn't be read") from err
    if len(wanted) > MAX_REGIONS:
        raise HTTPException(400, f"At most {MAX_REGIONS} regions per camera")
    have = {z.id: z for z in cam.zones}
    names: set[str] = {"full"}  # what the detector calls the whole picture
    for n, r in enumerate(wanted, 1):
        base = r["name"] or f"Region {n}"
        name, k = base, 2
        while name.lower() in names:
            name, k = f"{base[:60]} {k}", k + 1
        r["name"] = name
        names.add(name.lower())
    keep = {r["id"] for r in wanted if r["id"] in have}
    renamed = {have[r["id"]].name: r["name"] for r in wanted
               if r["id"] in have and have[r["id"]].name != r["name"]}
    for zid, zone in have.items():
        if zid not in keep:
            for a in db.scalars(select(Automation).where(Automation.region_id == zid)):
                a.region_id, a.region_gone = None, True
            cam.zones.remove(zone)
    for r in wanted:
        fields = {k: r[k] for k in ("name", "kind", "points", "min_motion_ratio")}
        if r["id"] in keep:
            keep.discard(r["id"])  # the same id twice: the second becomes a new region
            for k, v in fields.items():
                setattr(have[r["id"]], k, v)
        else:
            cam.zones.append(Zone(**fields))
    db.flush()
    if renamed:
        elsewhere = set(db.scalars(select(Zone.name).where(Zone.camera_id != cam.id)))
        for rule in db.scalars(select(Rule)):
            if rule.zone_names and (not rule.camera_ids or cam.id in rule.camera_ids):
                out = []
                for z in rule.zone_names:
                    new = renamed.get(z)
                    # An alert for every camera keeps the old name if another camera has it.
                    if new and not rule.camera_ids and z in elsewhere:
                        out.append(z)
                    out.append(new or z)
                rule.zone_names = list(dict.fromkeys(out))
    db.commit()
    db.refresh(cam)
    request.app.state.runtime.sync_monitors()
    return JSONResponse({"ok": True, "regions": regions_of(db, cam)})


# --- The picture to draw on -------------------------------------------------------

def grab(source: str, ffmpeg: str) -> bytes | None:
    """One picture from a stream or a recorded file, giving up after a few seconds."""
    cmd = [ffmpeg, "-nostdin", "-v", "error"]
    if source.startswith("rtsp"):
        cmd += ["-rtsp_transport", "tcp", "-timeout", "6000000",
                "-analyzeduration", "1000000", "-probesize", "1000000"]
    cmd += ["-i", source, "-frames:v", "1", "-q:v", "2", "-f", "image2", "-c:v", "mjpeg", "-"]
    try:
        done = subprocess.run(cmd, capture_output=True, timeout=15, check=True)
    except (subprocess.SubprocessError, OSError):
        return None
    return done.stdout or None


def from_recording(db: Session, request: Request, cam: Camera) -> bytes | None:
    """A picture from the newest recording, for cameras that don't answer or have no stream."""
    if not cam.recording_folder:
        return None
    settings, runtime = request.app.state.settings, request.app.state.runtime
    root = archive.root_for(db, settings, cam.recording_folder)
    days = sorted(days_on_disk(root, cam.recording_folder))
    settle = float(ss.get(db, "archive.settle_minutes")) * 60
    for day in reversed(days[-2:]):
        clips.sync_day(db, root, cam.recording_folder, day, runtime.tz, settle)
    db.commit()
    for clip in db.scalars(select(Clip).where(Clip.folder == cam.recording_folder)
                           .order_by(Clip.start.desc()).limit(3)):
        path = clips.file_of(root, clip)
        data = grab(str(path), settings.ffmpeg) if path else None
        if data:
            return data
    return None


@router.get("/api/cameras/{cam_id}/picture.jpg")
def picture(request: Request, cam_id: int, user: User = Depends(admin_user), db: Session = DB):
    """The sharpest picture there is: main stream, then small stream, then a recording."""
    cam = camera_or_404(db, cam_id)
    urls = [u for u in (cam.rtsp_url, cam.sub_rtsp_url) if u]
    db.commit()
    data = None
    for url in urls:
        data = data or grab(url, request.app.state.settings.ffmpeg)
    if data is None:
        mon = request.app.state.runtime.monitors.get(cam_id)
        data = (mon.latest_jpeg() if mon else None) or from_recording(db, request, cam)
    if data is None:
        raise HTTPException(404, "No picture available")
    return Response(data, media_type="image/jpeg", headers={"Cache-Control": "no-store"})
