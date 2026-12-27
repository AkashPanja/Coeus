"""The camera wall: timeline data, recorded files and live streams."""
from __future__ import annotations

import re
import time
from datetime import date, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from coeus import settings_store as ss
from coeus.db import get_db
from coeus.jobs import archive
from coeus.models import Camera, Clip, Event, User
from coeus.recordings import clips
from coeus.recordings.synology import days_on_disk
from coeus.security import current_user
from coeus.web.common import render

router = APIRouter()
DB = Depends(get_db, scope="function")
JOIN_SECONDS = 2.0  # files this close together read as one unbroken recording


def wall_cameras(db: Session, user: User) -> list[Camera]:
    cams = db.scalars(select(Camera).order_by(Camera.position, Camera.name))
    return [c for c in cams if user.can_see(c.id)]


def folder_roots(db: Session, settings, cams: list[Camera]) -> dict:
    return {c.recording_folder: archive.root_for(db, settings, c.recording_folder)
            for c in cams if c.recording_folder}


@router.get("/")
def wall(request: Request, user: User = Depends(current_user), db: Session = DB):
    request.state.user = user
    cams = wall_cameras(db, user)
    settings = request.app.state.settings
    return render(request, "wall.html", cams=cams, config={
        "tz": settings.timezone, "now": time.time(),
        "cameras": [{"id": c.id, "name": c.name, "rotate": c.rotate or 0,
                     "live": bool(c.rtsp_url or c.sub_rtsp_url),
                     "recorded": bool(c.recording_folder),
                     "passing": bool(c.upload_only)} for c in cams]})


@router.get("/api/days")
def recorded_days(request: Request, user: User = Depends(current_user), db: Session = DB):
    """Every day that has footage from a camera this user may see."""
    days: set[date] = set()
    for folder, root in folder_roots(db, request.app.state.settings,
                                     wall_cameras(db, user)).items():
        days.update(days_on_disk(root, folder))
    return {"days": sorted(d.isoformat() for d in days)}


@router.get("/api/timeline")
def timeline(request: Request, day: date, user: User = Depends(current_user), db: Session = DB):
    """One day of every camera: recorded files as [id, start, seconds], and events."""
    settings, runtime = request.app.state.settings, request.app.state.runtime
    start, end = clips.day_bounds(day, runtime.tz)
    cams = wall_cameras(db, user)
    roots = folder_roots(db, settings, cams)
    settle = float(ss.get(db, "archive.settle_minutes")) * 60
    out = []
    for cam in cams:
        rows = []
        if cam.recording_folder:
            root = roots[cam.recording_folder]
            # The day before may hold a file that runs past midnight.
            for d in (day - timedelta(days=1), day):
                clips.sync_day(db, root, cam.recording_folder, d, runtime.tz, settle)
            rows = [[c.id, round(c.start, 2), round(c.duration, 2)]
                    for c in clips.clips_between(db, cam.recording_folder, start, end)]
        out.append({"id": cam.id, "clips": rows})
    db.commit()
    clips.measure_later(roots, settings.ffprobe)
    ids = [c.id for c in cams]
    found = db.scalars(select(Event).where(Event.camera_id.in_(ids),
                                           Event.ts >= _utc(start), Event.ts < _utc(end))
                       .order_by(Event.ts))
    events = [{"id": e.id, "camera": e.camera_id, "t": _epoch(e.ts), "type": e.type,
               "person": e.person_name, "zone": e.zone, "picture": bool(e.snapshot_path)}
              for e in found]
    return {"day": day.isoformat(), "start": start, "end": end, "now": time.time(),
            "cameras": out, "events": events}


def _utc(epoch: float):
    from datetime import datetime
    return datetime.fromtimestamp(epoch, timezone.utc)


def _epoch(ts) -> float:
    return (ts if ts.tzinfo else ts.replace(tzinfo=timezone.utc)).timestamp()


@router.get("/media/clips/{clip_id}")
def clip_file(request: Request, clip_id: int, user: User = Depends(current_user),
              db: Session = DB):
    clip = db.get(Clip, clip_id)
    cam = db.scalar(select(Camera).where(Camera.recording_folder == clip.folder)) if clip else None
    if cam is None or not user.can_see(cam.id):
        raise HTTPException(404)
    path = clips.file_of(archive.root_for(db, request.app.state.settings, clip.folder), clip)
    if path is None:
        raise HTTPException(404, "The NAS has deleted this recording")
    return FileResponse(path, media_type="video/mp4",
                        headers={"Cache-Control": "private, max-age=3600"})


@router.get("/media/live/{cam_id}/{name}")
def live_file(request: Request, cam_id: int, name: str, user: User = Depends(current_user),
              db: Session = DB):
    cam = db.get(Camera, cam_id) if user.can_see(cam_id) else None
    url = (cam.sub_rtsp_url or cam.rtsp_url) if cam else ""
    if not url or not re.fullmatch(r"live\.m3u8|s\d{5,}\.ts", name):
        raise HTTPException(404)
    db.commit()  # don't hold the database while waiting for the camera
    path = request.app.state.runtime.live.file(cam_id, url, name)
    if path is None:
        if name == "live.m3u8":
            request.app.state.runtime.feeds.failed(cam_id)
        raise HTTPException(503, "The camera isn't answering")
    return FileResponse(path, headers={"Cache-Control": "no-store"}, media_type=(
        "application/vnd.apple.mpegurl" if name.endswith("m3u8") else "video/mp2t"))
