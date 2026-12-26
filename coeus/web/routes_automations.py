"""Automations: who may be let in, where to look, and what to call. Plus alerts (rules)."""
from __future__ import annotations

import json
import threading
from pathlib import Path

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from coeus import settings_store as ss
from coeus.automations import METHODS, TRIGGERS, new_token
from coeus.db import get_db
from coeus.models import Automation, Camera, GateCheck, Person, Rule, User, Zone
from coeus.security import admin_user
from coeus.vision import faces as fr
from coeus.web.common import flash, redirect, render
from coeus.web.routes_regions import regions_of

router = APIRouter()
DB = Depends(get_db, scope="function")

OUTCOME_TEXT = {
    "matched": "Recognised", "opened": "Recognised", "denied": "Known, not allowed",
    "no_match": "Not recognised", "no_face": "No face seen", "cooldown": "Skipped, just ran",
    "busy": "Busy", "error": "Problem", "disabled": "Off",
}
TRIGGER_TEXT = {"webhook": "Its address was called", "person": "A person walked in",
                "continuous": "Movement", "manual": "You pressed Try it now"}


def engine(request: Request):
    return request.app.state.runtime.automations


def base_url(request: Request) -> str:
    return request.app.state.settings.public_url.rstrip("/") or str(request.base_url).rstrip("/")


def hook_url(request: Request, token: str) -> str:
    return f"{base_url(request)}/api/hooks/{token}"


def one(db: Session, automation_id: int) -> Automation:
    row = db.get(Automation, automation_id)
    if row is None:
        raise HTTPException(404, "This automation doesn't exist any more")
    return row


def problem_of(row: Automation, cams: dict[int, Camera], regions: dict[int, Zone]) -> str:
    """Why an automation can't run, in words, or nothing."""
    if row.camera_id not in cams:
        return "Its camera was deleted. Choose another one."
    region = regions.get(row.region_id) if row.region_id is not None else None
    if row.region_gone or (row.region_id is not None and region is None):
        return "Its region was deleted. Choose another one."
    if region is not None and region.kind == "exclude":
        return f"{region.name} is now an ignored region. Choose another one."
    if not row.everyone and not row.person_ids:
        return "Nobody is allowed yet. Choose who it should recognise."
    cam = cams[row.camera_id]
    if row.enabled and row.trigger in ("person", "both") and not cam.monitor_enabled:
        return f"{cam.name} isn't watched live, so a person walking in can't start it."
    if not (cam.rtsp_url or cam.sub_rtsp_url):
        return f"{cam.name} has no live stream to look at."
    return ""


@router.get("/automations")
def page(request: Request, user: User = Depends(admin_user), db: Session = DB):
    request.state.user = user
    cams = {c.id: c for c in db.scalars(select(Camera))}
    regions = {z.id: z for z in db.scalars(select(Zone))}
    people = {p.id: p.name for p in db.scalars(select(Person).order_by(Person.name))}
    rows = db.scalars(select(Automation).order_by(Automation.name)).all()
    last = {a.id: db.scalar(select(GateCheck).where(GateCheck.automation_id == a.id)
                            .order_by(GateCheck.ts.desc()).limit(1)) for a in rows}
    known = {z.name for z in regions.values()} | {"full"}
    rules = db.scalars(select(Rule).order_by(Rule.name)).all()
    return render(request, "automations.html", rows=rows, cams=cams, regions=regions,
                  people=people, last=last, rules=rules,
                  problems={a.id: problem_of(a, cams, regions) for a in rows},
                  lost={r.id: [z for z in r.zone_names or [] if z not in known] for r in rules},
                  outcome_text=OUTCOME_TEXT, llm_ready=request.app.state.runtime.llm() is not None)


for _old in ("/gate", "/rules"):
    router.add_api_route(_old, lambda: redirect("/automations"), methods=["GET"],
                         include_in_schema=False)


@router.get("/automations/{automation_id}")
@router.get("/automations/new")  # registered first, being the lower one
def form(request: Request, automation_id: int | None = None, camera: int | None = None,
         user: User = Depends(admin_user), db: Session = DB):
    request.state.user = user
    cams = db.scalars(select(Camera).order_by(Camera.name)).all()
    if automation_id:
        row = one(db, automation_id)
    else:
        first = camera or next((c.id for c in cams if c.rtsp_url or c.sub_rtsp_url), None) or (
            cams[0].id if cams else None)
        row = Automation(name="", enabled=True, trigger="webhook", camera_id=first,
                         region_id=None, region_gone=False, everyone=False, person_ids=[],
                         method="local", llm_image="face", llm_min_confidence=0.75,
                         max_llm_calls=3, window_s=15, cooldown_s=30, token="",
                         action={"type": "webhook", "method": "POST", "url": ""})
    checks = db.scalars(select(GateCheck).where(GateCheck.automation_id == row.id)
                        .order_by(GateCheck.ts.desc()).limit(20)).all() if row.id else []
    cam_map = {c.id: c for c in cams}
    regions = {z.id: z for c in cams for z in c.zones}
    return render(request, "automation.html", a=row, cams=cams, checks=checks,
                  people=db.scalars(select(Person).order_by(Person.name)).all(),
                  problem=problem_of(row, cam_map, regions) if row.id else "",
                  hook=hook_url(request, row.token) if row.token else "",
                  outcome_text=OUTCOME_TEXT, trigger_text=TRIGGER_TEXT,
                  ha_ready=bool(ss.get(db, "ha.url") and ss.get(db, "ha.token")),
                  llm_ready=request.app.state.runtime.llm() is not None,
                  data={"cameras": {c.id: {"rotate": c.rotate or 0, "regions": regions_of(db, c)}
                                    for c in cams},
                        "region": row.region_id, "whole": bool(row.id) and row.region_id is None
                        and not row.region_gone, "actions": [row.action or {}]})


@router.post("/automations/save")
async def save(request: Request, user: User = Depends(admin_user), db: Session = DB):
    form = await request.form()
    raw_id = str(form.get("id") or "")
    row = one(db, int(raw_id)) if raw_id.isdigit() else Automation(token=new_token())
    back = f"/automations/{row.id}" if row.id else "/automations/new"
    try:
        actions = json.loads(str(form.get("actions") or "[]"))
        action = actions[0] if isinstance(actions, list) and actions else {}
        if action.get("type") == "webhook" and not str(action.get("url", "")).startswith(
                ("http://", "https://")):
            raise ValueError("Give the full address to call, starting with http:// or https://")
        if action.get("type") == "homeassistant" and action.get("mode", "service") == "service" \
                and "." not in str(action.get("service", "")):
            raise ValueError("Name the Home Assistant action, such as switch.turn_on")
        if action.get("type") not in ("webhook", "homeassistant"):
            raise ValueError("Choose what to call")
        cam_id = str(form.get("camera_id") or "")
        cam = db.get(Camera, int(cam_id)) if cam_id.isdigit() else None
        if cam is None:
            raise ValueError("Choose a camera")
        region = str(form.get("region") or "")
        zone = db.get(Zone, int(region)) if region.isdigit() else None
        if region != "whole" and (zone is None or zone.camera_id != cam.id
                                  or zone.kind == "exclude"):
            raise ValueError("Choose a region, or the whole picture")
        name = str(form.get("name") or "").strip()[:128]
        if not name:
            raise ValueError("Give it a name")

        def num(key, default, low, high):
            return max(low, min(high, float(form.get(key) or default)))
        numbers = {"llm_min_confidence": num("llm_min_confidence", .75, .3, .99),
                   "max_llm_calls": int(num("max_llm_calls", 3, 0, 10)),
                   "window_s": num("window_s", 15, 2, 60),
                   "cooldown_s": int(float(form.get("cooldown_s") or 0)
                                     and num("cooldown_s", 0, 0, 3600))}
    except (ValueError, TypeError, AttributeError) as err:
        db.rollback()
        known = isinstance(err, ValueError) and not isinstance(err, json.JSONDecodeError) \
            and "could not convert" not in str(err)
        flash(request, f"Not saved. {err if known else 'One of the values could not be read'}.",
              "error")
        return redirect(back)
    row.name, row.action, row.camera_id = name, action, cam.id
    row.region_id, row.region_gone = (zone.id if zone else None), False
    row.enabled = form.get("enabled") == "on"
    row.trigger = form.get("trigger") if form.get("trigger") in TRIGGERS else "webhook"
    row.method = form.get("method") if form.get("method") in METHODS else "local"
    row.llm_image = "frame" if form.get("llm_image") == "frame" else "face"
    row.everyone = form.get("who") == "everyone"
    row.person_ids = [int(x) for x in form.getlist("person_ids") if str(x).isdigit()]
    for key, value in numbers.items():
        setattr(row, key, value)
    if not row.id:
        db.add(row)
    note = ""
    if row.enabled and row.trigger in ("person", "both") and not cam.monitor_enabled \
            and (cam.rtsp_url or cam.sub_rtsp_url):
        busy = [c.name for c in db.scalars(select(Camera).where(Camera.monitor_enabled.is_(True)))]
        if len(busy) < max(1, int(ss.get(db, "live.max_cameras") or 1)):
            cam.monitor_enabled = True
            note = f" {cam.name} is now watched live for it."
        else:
            note = (f" It can't see people walk in yet: only {len(busy)} camera at a time is "
                    f"watched live, now {', '.join(busy)}. Change that on the camera's page.")
    db.commit()
    request.app.state.runtime.sync_monitors()
    flash(request, f"Saved {row.name}.{note}", "error" if "can't" in note else "ok")
    return redirect(f"/automations/{row.id}")


@router.post("/automations/{automation_id}/delete")
def delete(request: Request, automation_id: int, user: User = Depends(admin_user),
           db: Session = DB):
    row = one(db, automation_id)
    db.delete(row)
    flash(request, f"Deleted {row.name}")
    return redirect("/automations")


@router.post("/automations/{automation_id}/token")
def renew(request: Request, automation_id: int, user: User = Depends(admin_user),
          db: Session = DB):
    one(db, automation_id).token = new_token()
    flash(request, "It has a new address. The old one has stopped working.")
    return redirect(f"/automations/{automation_id}")


@router.post("/automations/{automation_id}/run")
def run_now(request: Request, automation_id: int, user: User = Depends(admin_user)):
    res = engine(request).run(automation_id, "manual")
    who = f": {res['person']}" if res.get("person") else ""
    flash(request, f"{OUTCOME_TEXT.get(res['outcome'], res['outcome'])}{who}. "
                   f"{res.get('detail', '')}", "ok" if res["outcome"] == "matched" else "error")
    return redirect(f"/automations/{automation_id}")


@router.post("/automations/{automation_id}/call")
def call_now(request: Request, automation_id: int, user: User = Depends(admin_user)):
    """Make the outgoing call without looking at the camera."""
    plan = engine(request).load(automation_id)
    if plan is None:
        raise HTTPException(404)
    res = engine(request).call(plan, "Test", 1.0)
    flash(request, f"{'It answered' if res.ok else 'The call failed'}: {res.detail[:200]}",
          "ok" if res.ok else "error")
    return redirect(f"/automations/{automation_id}")


@router.post("/automations/try-photo")
async def try_photo(request: Request, photo: UploadFile = File(...), use_llm: str = Form(""),
                    user: User = Depends(admin_user)):
    """Say who a photo shows, the way an automation would. Calls nothing."""
    runtime = request.app.state.runtime
    data = await photo.read()
    img = fr.decode_image(data) if len(data) < 15 * 1024 * 1024 else None
    if img is None:
        return JSONResponse({"ok": False, "error": "That file isn't a picture Coeus can read."})
    out: dict = {"ok": True, "faces": 0, "local": None, "llm": None}
    faces = []
    try:
        backend = runtime.face_backend()
        faces = sorted(backend.detect(img), key=lambda f: f.bbox[2] * f.bbox[3], reverse=True)
        out["faces"] = len(faces)
        if faces:
            out["size"] = min(faces[0].bbox[2:])
            m = runtime.gallery.match(backend.embed(img, faces[0]),
                                      float(runtime._config().get("faces.threshold") or 0.363))
            out["local"] = {"name": m.name if m.known else None, "confidence": round(m.score, 3)}
    except Exception as err:  # noqa: BLE001
        out["local_error"] = str(err)
    if use_llm:
        try:
            pic = fr.crop(img, faces[0].bbox, pad=0.4) if faces else img
            _, name, conf, reason = engine(request)._llm_identify(pic)
            out["llm"] = {"name": name or None, "confidence": round(conf, 3), "reason": reason}
        except Exception as err:  # noqa: BLE001
            out["llm_error"] = str(err)
    return JSONResponse(out)


@router.get("/media/gate/{check_id}")
def picture(check_id: int, user: User = Depends(admin_user), db: Session = DB):
    row = db.get(GateCheck, check_id)
    if row is None or not row.snapshot_path or not Path(row.snapshot_path).exists():
        raise HTTPException(404)
    return FileResponse(row.snapshot_path, media_type="image/jpeg")


# --- Incoming calls ---------------------------------------------------------------

@router.api_route("/api/hooks/{token}", methods=["GET", "POST"])
@router.api_route("/api/hooks/gate/{token}", methods=["GET", "POST"])  # before automations
def incoming(request: Request, token: str, wait: bool = True):
    """Start one automation. Call it from Home Assistant, a doorbell, n8n, curl...

    wait=true (default) answers when the check ends, with the result; wait=false answers at
    once with 202 and checks in the background.
    """
    plan = engine(request).by_token(token)
    if plan is None:
        raise HTTPException(404)
    if not plan.enabled or not plan.by_webhook:
        return JSONResponse({"outcome": "disabled", "detail": "This automation is switched off, "
                             "or doesn't start from its address."}, status_code=409)
    if not wait:
        threading.Thread(target=engine(request).run, args=(plan.id, "webhook"),
                         daemon=True).start()
        return JSONResponse({"outcome": "started"}, status_code=202)
    res = engine(request).run(plan.id, "webhook")
    return JSONResponse(res, status_code=409 if res["outcome"] == "disabled" else 200)
