"""Cameras whose stream addresses come from the camera itself (ONVIF).

The answers are kept in the same two columns as typed addresses, so recorder, live view, motion
and automations need not know the difference. The camera is asked again when a stream fails.
"""
from __future__ import annotations

import logging
import threading
import time
from typing import Any

from sqlalchemy import select

from coeus.db import session_scope
from coeus.models import Camera
from coeus.recorder import NO_ROOM
from coeus.vision import onvif

log = logging.getLogger(__name__)
SOON, LATEST = 60, 15 * 60  # seconds between questions while something is wrong
AFTER_REFUSED = 6 * 3600  # asking again with a wrong password can lock the camera's account
TROUBLE_FOR = 20  # a stream may drop for a moment


def identity(cam: Camera) -> tuple:
    """What a camera's stream shows: changes when it is another camera."""
    if cam.feed == "onvif":
        return "onvif", cam.onvif_host, cam.onvif_port, cam.onvif_source
    return ("rtsp", cam.rtsp_url)


def _question(cam: Camera) -> tuple:
    return (cam.feed, cam.onvif_host, cam.onvif_port, cam.onvif_user, cam.onvif_password,
            cam.onvif_source)


def fill_in(cam: Camera, steps: list[str] | None = None) -> str:
    """Ask the camera and put its answer into `cam`. Returns what went wrong, or ""."""
    steps = [] if steps is None else steps
    try:
        answer = onvif.ask(cam.onvif_host, cam.onvif_port or 80, cam.onvif_user,
                           cam.onvif_password)
    except onvif.OnvifError as err:
        steps += err.steps
        cam.onvif_error = f"{err.kind}: {err}"
        return str(err)
    steps += answer.steps
    main, small = answer.streams(cam.onvif_source)
    if cam.onvif_source and cam.onvif_source not in answer.sources:
        cam.onvif_error = "stream: The recorder no longer has this camera. Choose it again."
        return cam.onvif_error.partition(": ")[2]
    cam.onvif_port, cam.onvif_error = answer.port, ""
    cam.rtsp_url, cam.sub_rtsp_url = main.uri, small.uri if small else ""
    return ""


class Feeds:
    """Notices streams that stopped, and asks their cameras again."""

    def __init__(self, runtime: Any):
        self.rt = runtime
        self._next: dict[int, float] = {}
        self._wait: dict[int, float] = {}
        self.steps: dict[int, list[str]] = {}  # the last question to each camera, for a report
        self._failing: dict[int, float] = {}  # live view found nothing at this address
        self._lock = threading.Lock()

    def failed(self, cam_id: int) -> None:
        """Somebody wanted to watch and the camera didn't answer."""
        self._failing[cam_id] = time.time()

    def forget(self, cam_id: int) -> None:
        """The camera was saved: start afresh."""
        for d in (self._next, self._wait, self._failing):
            d.pop(cam_id, None)

    def _in_trouble(self, cam: Camera, now: float) -> bool:
        if not cam.rtsp_url or cam.onvif_error or cam.id in self._failing:
            return True
        rec = self.rt.recorders.recorders.get(cam.id)
        if rec and rec.error and not rec.ok_since and rec.error != NO_ROOM \
                and now - rec.down_since > TROUBLE_FOR:
            return True
        mon = self.rt.monitors.get(cam.id)
        return bool(mon and mon.status.state in ("error", "reconnecting"))

    def check(self, now: float | None = None) -> None:
        """Every minute."""
        if not self._lock.acquire(blocking=False):
            return
        try:
            now, changed = now or time.time(), False
            with session_scope() as db:
                cams = list(db.scalars(select(Camera).where(Camera.feed == "onvif",
                                                            Camera.onvif_host != "")))
                db.expunge_all()
            for cam in cams:
                if not self._in_trouble(cam, now):
                    self._wait.pop(cam.id, None)
                    self._next.pop(cam.id, None)
                elif now >= self._next.get(cam.id, 0):
                    changed |= self._ask(cam, now)
            if changed:
                self.rt.sync_monitors()
        finally:
            self._lock.release()

    def _ask(self, cam: Camera, now: float) -> bool:
        asked = _question(cam)
        steps = self.steps[cam.id] = []
        wrong = fill_in(cam, steps)
        refused = cam.onvif_error.startswith("login:")
        wait = min(LATEST, self._wait.get(cam.id, SOON / 2) * 2)
        self._wait[cam.id] = wait
        self._next[cam.id] = now + (AFTER_REFUSED if refused else wait)
        self._failing.pop(cam.id, None)
        with session_scope() as db:
            row = db.get(Camera, cam.id)
            if row is None or _question(row) != asked:
                return False  # changed meanwhile
            if wrong:
                if row.onvif_error != cam.onvif_error:
                    log.warning("ONVIF, %s: %s", cam.name, wrong)
                row.onvif_error = cam.onvif_error
                return False
            new = (row.rtsp_url, row.sub_rtsp_url) != (cam.rtsp_url, cam.sub_rtsp_url)
            row.onvif_port, row.onvif_error = cam.onvif_port, ""
            row.rtsp_url, row.sub_rtsp_url = cam.rtsp_url, cam.sub_rtsp_url
        if new:
            log.info("ONVIF, %s: the camera named new stream addresses", cam.name)
        return new
