"""Automations: recognise an allowed person in one region of a camera, then call something.

A run starts when the automation's own webhook address is called (a doorbell, Home Assistant,
n8n), when a person walks into its region, or from its page. Coeus then watches the region for
a few seconds and, on the first allowed face, calls the webhook or Home Assistant action.

A photo of a face can fool face matching. This is a convenience, not a lock.

Ways to recognise someone:
* local      match the face on this device (fast, private)
* llm        send the picture to the AI provider; it answers with a name and a confidence
* local+llm  on this device first; ask the AI only when the face isn't recognised
* both       this device AND the AI must name the same person (strictest)
"""
from __future__ import annotations

import logging
import secrets
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import TYPE_CHECKING

import cv2
import numpy as np
from sqlalchemy import select

from coeus import settings_store as ss
from coeus.actions.engine import ActionResult, run_homeassistant, run_webhook
from coeus.db import session_scope
from coeus.models import Automation, Camera, GateCheck, Person, Zone
from coeus.vision.faces import Match, crop
from coeus.vision.motion import ZoneSpec
from coeus.vision.regions import faces_in, mark, person_in, view_of

if TYPE_CHECKING:
    from coeus.services import Runtime

log = logging.getLogger(__name__)

TRIGGERS = ("webhook", "person", "both")
METHODS = ("local", "llm", "local+llm", "both")
SMALL_FACE = 60  # pixels; below this a miss is probably the picture, not the person
INTERVAL = 0.3   # pause between looks


def new_token() -> str:
    return secrets.token_urlsafe(24)


@dataclass
class Plan:
    """Everything one run needs, read from the database at its start."""
    id: int
    name: str
    enabled: bool
    trigger: str
    camera_id: int | None
    camera: str = ""
    turn: int = 0
    region: ZoneSpec | None = None      # None = the whole picture
    region_gone: bool = False
    ignore: list[ZoneSpec] = field(default_factory=list)
    allowed: set[int] | None = None     # None = everyone in People
    method: str = "local"
    llm_image: str = "face"
    llm_min_confidence: float = 0.75
    max_llm_calls: int = 3
    window_s: float = 15.0
    cooldown_s: int = 30
    interval_s: float = INTERVAL
    action: dict = field(default_factory=dict)

    @property
    def uses_llm(self) -> bool:
        return self.method in ("llm", "local+llm", "both")

    @property
    def by_webhook(self) -> bool:
        return self.trigger in ("webhook", "both")

    @property
    def by_person(self) -> bool:
        return self.trigger in ("person", "both")


@dataclass
class Verdict:
    outcome: str                  # matched | denied | no_match | no_face | ...
    person_id: int | None = None
    person_name: str = ""
    confidence: float = 0.0
    source: str = ""              # on-device | llm | both
    detail: str = ""


def decide(method: str, allowed: set[int] | None, local: Match | None,
           llm: tuple[int | None, str, float] | None, llm_min: float) -> Verdict | None:
    """Decide for one face. Returns None when undecided (keep looking).

    allowed=None means everyone in People. llm is (person_id, name, confidence) or None.
    """
    def verdict(pid, name, score, source):
        ok = pid is not None and (allowed is None or pid in allowed)
        return Verdict("matched" if ok else "denied", pid, name, score, source)

    llm_known = llm is not None and llm[0] is not None and llm[2] >= llm_min
    on_device = bool(local and local.known)
    if method == "both":
        if not on_device or llm is None:
            return None
        if llm_known and llm[0] == local.person_id:
            return verdict(local.person_id, local.name, min(local.score, llm[2]), "both")
        return Verdict("no_match", local.person_id, local.name, local.score, "both",
                       f"This device says {local.name}, the AI says "
                       f"{llm[1] or 'unknown'} ({llm[2]:.2f}).")
    if on_device and method in ("local", "local+llm"):
        return verdict(local.person_id, local.name, local.score, "on-device")
    if llm_known and method in ("llm", "local+llm"):
        return verdict(llm[0], llm[1], llm[2], "llm")
    return None


class LatestFrame:
    """Reads a stream as fast as it comes and keeps only the newest picture.

    Without this, every look would get the next *buffered* picture, and a 15-second check would
    only see the first second or two.
    """

    def __init__(self, url: str):
        self.cap = cv2.VideoCapture(url, cv2.CAP_FFMPEG)
        self._frame, self._lock, self._stop = None, threading.Lock(), threading.Event()
        self.ended = False
        if not self.cap.isOpened():
            self.cap.release()
            raise RuntimeError("Can't open the camera's stream.")
        self._thread = threading.Thread(target=self._pump, daemon=True, name="latest-frame")
        self._thread.start()

    def _pump(self) -> None:
        misses = 0
        while not self._stop.is_set() and misses < 50:
            ok, frame = self.cap.read()
            if not ok:
                misses += 1
                time.sleep(0.02)
                continue
            misses = 0
            with self._lock:
                self._frame = frame
        self.ended = True
        self.cap.release()

    def __call__(self):
        with self._lock:
            frame, self._frame = self._frame, None
        return frame

    def close(self) -> None:
        self._stop.set()


class Automations:
    def __init__(self, runtime: Runtime):
        self.rt = runtime
        self._busy = threading.Lock()  # one run at a time: a small NAS has no room for two
        self._last_match: dict[int, float] = {}
        self._last_auto: dict[int, float] = {}

    # -- plans -----------------------------------------------------------------
    @staticmethod
    def plan(db, row: Automation) -> Plan:
        cam = db.get(Camera, row.camera_id) if row.camera_id else None
        region, gone, ignore = None, bool(row.region_gone), []
        if row.region_id is not None:
            zone = db.get(Zone, row.region_id)
            gone = gone or zone is None or zone.camera_id != row.camera_id
            region = None if gone else ZoneSpec(zone.name, zone.points or [])
        if cam:
            ignore = [ZoneSpec(z.name, z.points or [], "exclude") for z in cam.zones
                      if z.kind == "exclude"]
        return Plan(row.id, row.name, bool(row.enabled),
                    row.trigger if row.trigger in TRIGGERS else "webhook",
                    cam.id if cam else None, cam.name if cam else "",
                    (cam.rotate or 0) if cam else 0, region, gone, ignore,
                    None if row.everyone else {int(p) for p in row.person_ids or []},
                    row.method if row.method in METHODS else "local", row.llm_image,
                    row.llm_min_confidence, row.max_llm_calls, row.window_s, row.cooldown_s,
                    INTERVAL, row.action or {})

    def load(self, automation_id: int) -> Plan | None:
        with session_scope() as db:
            row = db.get(Automation, automation_id)
            return self.plan(db, row) if row else None

    def by_token(self, token: str) -> Plan | None:
        with session_scope() as db:
            row = db.scalar(select(Automation).where(Automation.token == token)) if token else None
            return self.plan(db, row) if row else None

    # -- pictures --------------------------------------------------------------
    def _frame_source(self, cam_id: int):
        """A callable returning a fresh picture (or None), plus a close() function.

        The sharp main stream is used where there is one: on the small stream used for motion,
        a face at the gate can be only a few pixels wide.
        """
        with session_scope() as db:
            cam = db.get(Camera, cam_id)
            sharp, small = (cam.rtsp_url, cam.sub_rtsp_url) if cam else ("", "")
        mon = self.rt.monitors.get(cam_id)
        if mon is not None and mon.status.state == "online" and mon.cfg.url == (sharp or small):
            last = [0.0]

            def from_monitor():
                frame, at = mon.latest_frame()
                if frame is None or at == last[0]:
                    return None
                last[0] = at
                return frame
            return from_monitor, lambda: None
        if not (sharp or small):
            raise RuntimeError("The camera has no stream address.")
        source = LatestFrame(sharp or small)
        return source, source.close

    # -- the AI provider ---------------------------------------------------------
    def _llm_identify(self, image: np.ndarray) -> tuple[int | None, str, float, str]:
        provider = self.rt.llm()
        if provider is None:
            raise RuntimeError("No AI provider is chosen in Settings.")
        ok, buf = cv2.imencode(".jpg", image, [cv2.IMWRITE_JPEG_QUALITY, 90])
        ident = provider.identify(buf.tobytes(), self.rt.reference_images())
        pid = None
        if ident.name:
            with session_scope() as db:
                pid = db.scalar(select(Person.id).where(Person.name == ident.name))
        return pid, ident.name or "", float(ident.confidence), ident.reason

    # -- one look ----------------------------------------------------------------
    def look(self, frame: np.ndarray, plan: Plan, budget: list[int],
             seen: dict) -> Verdict | None:
        """Look at one picture. Notes what it saw in `seen`: faces, size, box."""
        backend = self.rt.face_backend()
        view, faces = None, []
        if plan.method != "llm" or plan.llm_image == "face":
            view, faces = faces_in(backend, frame, plan.region, plan.ignore, plan.turn)
        threshold = float(self.rt._config().get("faces.threshold") or 0.363)
        seen["faces"] = seen.get("faces", 0) + len(faces)
        pending: Verdict | None = None
        for face, box in faces[:3]:
            size = min(box[2], box[3])
            if size >= seen.get("size", 0):
                seen["size"], seen["box"], seen["frame"] = size, box, frame
            local = None
            if plan.method != "llm":
                local = self.rt.gallery.match(backend.embed(view.image, face), threshold)
            want_llm = plan.uses_llm and (
                plan.method == "llm"
                or (plan.method == "local+llm" and not (local and local.known))
                or (plan.method == "both" and local is not None and local.known))
            llm = None
            if want_llm and budget[0] > 0:
                budget[0] -= 1
                pic = (crop(view.image, face.bbox, pad=0.4) if plan.llm_image == "face"
                       else view.image)
                pid, name, conf, _ = self._llm_identify(pic)
                llm = (pid, name, conf)
            v = decide(plan.method, plan.allowed, local, llm, plan.llm_min_confidence)
            if v and v.outcome == "matched":
                seen["box"], seen["frame"] = box, frame
                return v
            pending = pending or v
        if not faces and plan.method == "llm" and plan.llm_image == "frame" and budget[0] > 0:
            budget[0] -= 1
            cut = view_of(frame, plan.region, plan.turn)
            pid, name, conf, reason = self._llm_identify(cut.image if cut else frame)
            v = decide("llm", plan.allowed, None, (pid, name, conf), plan.llm_min_confidence)
            if v:
                v.detail = reason
                return v
        return pending

    # -- a run -------------------------------------------------------------------
    def run(self, automation_id: int, trigger: str, window_s: float | None = None) -> dict:
        """Watch the region until an allowed person is seen or the time is up."""
        plan = self.load(automation_id)
        if plan is None or not plan.enabled:
            return {"outcome": "disabled", "detail": "This automation is switched off."}
        if plan.camera_id is None:
            return {"outcome": "disabled", "detail": "Its camera was deleted. Choose another."}
        if plan.region_gone:
            return {"outcome": "disabled", "detail": "Its region was deleted. Choose another."}
        return self.run_plan(plan, trigger, window_s)

    def run_plan(self, plan: Plan, trigger: str, window_s: float | None = None) -> dict:
        if not self._busy.acquire(timeout=2 if trigger == "webhook" else 0):
            return {"outcome": "busy", "detail": "Another check is running."}
        t0 = time.monotonic()
        budget, seen, verdict, frame = [max(0, plan.max_llm_calls)], {}, None, None
        try:
            if t0 - self._last_match.get(plan.id, -1e9) < plan.cooldown_s:
                return self._record(trigger, plan, Verdict(
                    "cooldown", detail="It ran for someone moments ago."), None, t0, budget)
            next_frame, close = self._frame_source(plan.camera_id)
            try:
                deadline = time.monotonic() + (window_s or plan.window_s)
                while time.monotonic() < deadline:
                    fresh = next_frame()
                    if fresh is None:
                        time.sleep(0.03)
                        continue
                    frame = fresh
                    v = self.look(frame, plan, budget, seen)
                    verdict = v or verdict
                    if v and v.outcome == "matched":
                        break
                    time.sleep(plan.interval_s)
            finally:
                close()
            if frame is None:
                self.rt.feeds.failed(plan.camera_id)
            if verdict is None:
                verdict = self._nobody(frame, seen)
            shown = seen.get("frame", frame)
            if shown is not None:
                shown = mark(shown, plan.region, seen.get("box"))
            return self._record(trigger, plan, verdict, shown, t0, budget)
        except Exception as err:  # noqa: BLE001
            log.exception("automation %s failed", plan.name)
            return self._record(trigger, plan, Verdict("error", detail=str(err)), frame, t0,
                                budget)
        finally:
            self._busy.release()

    @staticmethod
    def _nobody(frame, seen: dict) -> Verdict:
        if frame is None:
            return Verdict("error", detail="The camera sent no picture.")
        if not seen.get("faces"):
            return Verdict("no_face", detail="No face seen in the region.")
        size = seen.get("size", 0)
        return Verdict("no_match", detail="Nobody recognised." + (
            f" The clearest face was only {size} pixels wide; about 80 or more works well."
            if size < SMALL_FACE else ""))

    # -- a person walks in ---------------------------------------------------------
    def on_activity(self, camera_id: int, frame: np.ndarray, regions: set[str]) -> None:
        """Called by the live monitor when something moves; looks for a person in the regions
        of this camera's automations, and starts a run when one is there."""
        now = time.monotonic()
        with session_scope() as db:
            rows = db.scalars(select(Automation).where(
                Automation.camera_id == camera_id, Automation.enabled.is_(True),
                Automation.trigger.in_(("person", "both")))).all()
            plans = [self.plan(db, r) for r in rows]
        for plan in plans:
            if plan.region_gone or (plan.region and regions and plan.region.name not in regions
                                    and "full" not in regions):
                continue
            if now - self._last_auto.get(plan.id, -1e9) < 2 or \
                    now - self._last_match.get(plan.id, -1e9) < plan.cooldown_s:
                continue
            self._last_auto[plan.id] = now
            try:
                if person_in(self.rt.person_detector(), frame, plan.region, plan.ignore,
                             plan.turn) is None:
                    continue
            except Exception as err:  # noqa: BLE001 - no person model: let the face decide
                log.warning("person detection unavailable: %s", err)
            threading.Thread(target=self.run, args=(plan.id, "person", min(plan.window_s, 8.0)),
                             daemon=True, name=f"automation-{plan.id}").start()

    # -- the call --------------------------------------------------------------------
    def call(self, plan: Plan, person: str, confidence: float) -> ActionResult:
        import httpx
        now = datetime.now(self.rt.tz)
        vars_ = {"person": person, "confidence": f"{confidence:.2f}", "camera": plan.camera,
                 "zone": plan.region.name if plan.region else "",
                 "region": plan.region.name if plan.region else "", "automation": plan.name,
                 "event_type": "person_recognised", "time": now.strftime("%Y-%m-%d %H:%M:%S"),
                 "iso_time": now.isoformat(), "event_id": "", "description": "",
                 "snapshot_url": ""}
        conf = self.rt._config()
        try:
            with httpx.Client(timeout=10) as client:
                if plan.action.get("type") == "webhook":
                    return run_webhook(plan.action, vars_, client)
                return run_homeassistant(plan.action, vars_, client, conf.get("ha.url", ""),
                                         conf.get("ha.token", ""))
        except Exception as err:  # noqa: BLE001
            return ActionResult(False, f"{type(err).__name__}: {err}")

    def _record(self, trigger: str, plan: Plan, v: Verdict, picture, t0: float,
                budget: list[int]) -> dict:
        action_ok = None
        if v.outcome == "matched":
            res = self.call(plan, v.person_name, v.confidence)
            action_ok = res.ok
            if res.ok:
                self._last_match[plan.id] = time.monotonic()
            v.detail = (v.detail + " " if v.detail else "") + (
                "Called it: " if res.ok else "The call failed: ") + res.detail[:200]
        snap = ""
        if picture is not None:
            d = self.rt.settings.media_dir / "gate"
            d.mkdir(parents=True, exist_ok=True)
            path = d / f"{datetime.now(timezone.utc):%Y%m%d-%H%M%S%f}.jpg"
            cv2.imwrite(str(path), picture, [cv2.IMWRITE_JPEG_QUALITY, 85])
            snap = str(path)
        took = int((time.monotonic() - t0) * 1000)
        with session_scope() as db:
            row = GateCheck(automation_id=plan.id, trigger=trigger, outcome=v.outcome,
                            method=plan.method, person_id=v.person_id,
                            person_name=v.person_name, confidence=v.confidence, source=v.source,
                            snapshot_path=snap, action_ok=action_ok, detail=v.detail[:2000],
                            duration_ms=took, llm_calls=max(0, plan.max_llm_calls) - budget[0])
            db.add(row)
            db.flush()
            check_id = row.id
        return {"check_id": check_id, "outcome": v.outcome,
                "opened": v.outcome == "matched" and bool(action_ok),  # the old gate's field
                "called": action_ok is True, "person": v.person_name or None,
                "confidence": round(v.confidence, 3), "source": v.source, "detail": v.detail,
                "duration_ms": took}


def carry_over_gate(db) -> None:
    """Turn the single gate setup of older versions into an automation, once.

    It keeps its webhook token, so whatever calls the old address goes on working.
    """
    old = ss.get(db, "gate") or {}
    if not old or old.get("carried_over"):
        return
    if old.get("camera_id") or old.get("enabled"):
        people = [int(p) for p in old.get("person_ids") or []]
        cam_id = old.get("camera_id")
        db.add(Automation(
            name="Gate", token=old.get("token") or new_token(),
            enabled=bool(old.get("enabled")) and db.get(Camera, cam_id or 0) is not None,
            trigger={"continuous": "person", "both": "both"}.get(old.get("mode"), "webhook"),
            camera_id=cam_id if db.get(Camera, cam_id or 0) else None,
            everyone=not people, person_ids=people, method=old.get("method") or "local",
            llm_image=old.get("llm_image") or "face",
            llm_min_confidence=float(old.get("llm_min_confidence") or 0.75),
            max_llm_calls=int(old.get("max_llm_calls") if old.get("max_llm_calls") is not None
                              else 3),
            window_s=float(old.get("window_s") or 15), cooldown_s=int(old.get("cooldown_s") or 0),
            action=old.get("action") or {}))
    ss.set_(db, "gate", {**old, "carried_over": True})
