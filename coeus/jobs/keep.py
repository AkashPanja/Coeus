"""What happens to the recordings Coeus makes itself.

Nothing here ever touches the mounted Surveillance Station folder. Every delete goes through
`_delete_own`, which refuses any path outside Coeus's own recordings.

A file counts as backed up only when YouTube has finished with its video (`confirmed`), not
when the upload ended: YouTube can still reject a video or fail to read it.
"""
from __future__ import annotations

import logging
import shutil
import threading
import time
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.orm import Session

from coeus import notify
from coeus import settings_store as ss
from coeus.config import Settings
from coeus.db import session_scope
from coeus.jobs import archive
from coeus.models import ArchiveJob, Camera, YouTubeAccount
from coeus.recorder import CLIP_SECONDS, space_used
from coeus.recordings import merge as mg
from coeus.recordings.synology import Segment, parse_segment_name, scan_segments
from coeus.youtube import uploader as yt

log = logging.getLogger(__name__)
UPLOAD_HOURS = (1, 2, 3, 4, 6, 8, 12)  # each divides a day, so a part always has its own number
PARTS_OF_A_NORMAL_DAY = 3
STUCK_AFTER = timedelta(days=2)
GB = 1024 ** 3
_cycle_lock = threading.Lock()


# --- Deleting ----------------------------------------------------------------------------

def _delete_own(settings: Settings, folder: str, path: str | Path) -> bool:
    """Delete one of Coeus's own files. Anything else is left alone."""
    base = (settings.own_recordings_dir / folder).resolve()
    real = Path(path).resolve()
    if base.parent != settings.own_recordings_dir.resolve() or real.parent != base \
            or settings.recordings_dir.resolve() in real.parents \
            or parse_segment_name(real.name) is None:
        log.error("not deleting %s: it isn't one of the recordings Coeus made", path)
        return False
    existed = real.exists()
    real.unlink(missing_ok=True)
    return existed


def _paths(job: ArchiveJob) -> list[str]:
    return [s["path"] for s in job.segments or []] + list(job.skipped or [])


def _jobs_of(db: Session, folder: str) -> list[ArchiveJob]:
    return list(db.scalars(select(ArchiveJob).where(ArchiveJob.camera_folder == folder)))


def clean_own_recordings(settings: Settings, now: float | None = None) -> int:
    """Delete Coeus's own old recordings by the rule in Settings."""
    now, n = now or time.time(), 0
    with session_scope() as db:
        rule = ss.get(db, "recorder.delete_rule")
        oldest = now - max(1, int(ss.get(db, "recorder.keep_days") or 7)) * 86400
        plan = []
        for cam in db.scalars(select(Camera).where(Camera.source == "coeus")):
            if not cam.recording_folder:
                continue
            # A camera without backup has nothing to wait for; its days simply run out.
            safe = None if rule == "age" or not (cam.archive_enabled or cam.upload_only) else {
                p for j in _jobs_of(db, cam.recording_folder)
                for p in (_paths(j) if j.status == "cancelled" or (
                    j.status == "done" and j.confirmed == "yes") else [])}
            plan.append((cam.recording_folder, safe))
    if rule not in ("uploaded", "age"):
        return 0
    for folder, safe in plan:
        for path in (settings.own_recordings_dir / folder).glob("*.mp4"):
            info = parse_segment_name(path.name)
            if info and info["utc_start"].timestamp() < oldest \
                    and (safe is None or str(path) in safe):
                n += _delete_own(settings, folder, path)
    return n


def delete_uploaded(settings: Settings) -> int:
    """Cameras without a local copy: delete what YouTube has for certain."""
    n = 0
    with session_scope() as db:
        jobs = db.scalars(select(ArchiveJob).join(
            Camera, Camera.recording_folder == ArchiveJob.camera_folder).where(
            Camera.upload_only.is_(True), Camera.source == "coeus",
            ArchiveJob.status == "done", ArchiveJob.confirmed == "yes",
            ArchiveJob.cleaned.is_not(True))).unique().all()
        # Files that couldn't be read aren't on YouTube; they go by age (clean_own_recordings).
        todo = [(j.id, j.camera_folder, [s["path"] for s in j.segments or []]) for j in jobs]
    for job_id, folder, paths in todo:
        n += sum(_delete_own(settings, folder, p) for p in paths)
        archive._set(job_id, cleaned=True)
    return n


# --- Does YouTube really have it? -----------------------------------------------------------

def confirm_uploads(settings: Settings, now: datetime | None = None) -> None:
    """Ask YouTube what became of finished uploads."""
    now = now or datetime.now(timezone.utc)
    waiting: dict[int, list[tuple[int, str]]] = defaultdict(list)
    with session_scope() as db:
        for job in db.scalars(select(ArchiveJob).where(
                ArchiveJob.status == "done", ArchiveJob.confirmed == "",
                ArchiveJob.video_id != "")):
            acct = job.uploaded_to
            if acct is None:  # uploaded by an older version
                _, a = archive._job_account(db, job)
                acct = a.id if a else None
            if acct is not None:
                waiting[acct].append((job.id, job.video_id))
        accounts = {a.id: a.credentials for a in db.scalars(select(YouTubeAccount))
                    if a.connected and not a.auth_error}
    for acct, items in waiting.items():
        if acct not in accounts:
            continue
        try:
            states = yt.upload_states(yt.build_service(accounts[acct], _saver(acct)),
                                      [v for _, v in items])
        except Exception as err:  # noqa: BLE001 - asked again in a few minutes
            log.warning("could not ask YouTube about finished uploads: %s", err)
            continue
        for job_id, video in items:
            _take_state(settings, job_id, video, *states[video], now)


def _saver(account_id: int):
    def save(info: dict) -> None:
        with session_scope() as db:
            acct = db.get(YouTubeAccount, account_id)
            if acct:
                acct.credentials = info
    return save


REASONS = {"duplicate": "it is a copy of another video", "length": "it is too long",
           "copyright": "of a copyright claim", "claim": "of a copyright claim",
           "inappropriate": "of its content", "termsOfUse": "of its terms of use",
           "trademark": "of a trademark", "legal": "of a legal complaint",
           "uploaderAccountClosed": "the channel is closed",
           "uploaderAccountSuspended": "the channel is suspended",
           "codec": "it couldn't read the video", "conversion": "it couldn't convert the video",
           "emptyFile": "the file was empty", "invalidFile": "it couldn't read the file",
           "tooSmall": "the file is too small", "uploadAborted": "the upload was cut off"}


def _take_state(settings: Settings, job_id: int, video: str, state: str, reason: str,
                now: datetime) -> None:
    with session_scope() as db:
        job = db.get(ArchiveJob, job_id)
        if job is None or job.status != "done" or job.video_id != video:
            return
        what = archive.job_name(job)
        at = job.uploaded_at
        age = now - (at if at is None or at.tzinfo else at.replace(tzinfo=timezone.utc)) \
            if at else timedelta(days=365)
        ours = any((settings.own_recordings_dir / job.camera_folder) in Path(p).parents
                   and Path(p).exists() for p in _paths(job))
        if state == "processed":
            job.confirmed = "yes"
            return
        if state == "processing":
            if job.uploaded_at and age > STUCK_AFTER:
                job.error = "YouTube hasn't finished with this video yet"
                stuck = True
            else:
                return
        else:
            stuck = False
        if not stuck and state == "gone":
            if age < timedelta(hours=1):
                return  # too new to be listed
            if not ours:
                job.confirmed = "gone"  # deleted there; nothing here depends on it
            if not ours or job.uploaded_to is None:  # None: maybe another account's video
                return
        if not stuck:
            why = {"gone": "it isn't there any more"}.get(state) or REASONS.get(
                reason, reason or "it gave no reason")
            job.yt_failures = (job.yt_failures or 0) + 1
            again = state == "failed" and job.yt_failures < archive.max_tries(db)
            job.video_id, job.visibility = "", ""
            job.status = "pending" if again else "failed"
            job.next_try_at = now + timedelta(minutes=10) if again else None
            verb = {"gone": "YouTube no longer has this video", "rejected":
                    "YouTube rejected this video"}.get(state, "YouTube couldn't use this video")
            job.error = f"{verb}: {why}" if state != "gone" else verb
            if again:
                return
            said = job.error
    if stuck:
        notify.problem(settings, f"stuck:{job_id}", f"YouTube is still busy with {what}",
                       "It was uploaded over two days ago and YouTube hasn't finished with it. "
                       "Coeus keeps its own recordings of that time until it has.")
    else:
        notify.problem(settings, f"rejected:{job_id}", f"{what} isn't on YouTube",
                       f"{said}.\n\nNothing was deleted because of this upload. Press Try again on "
                       "Backup > Queue to upload it once more.")


# --- Cameras without a local copy -------------------------------------------------------------

def upload_hours(db: Session, account: YouTubeAccount | None) -> int:
    """Hours per video: the chosen length, or longer if YouTube's daily limit needs it."""
    want = int(ss.get(db, "recorder.upload_hours") or 3)
    want = want if want in UPLOAD_HOURS else 3
    if account is None:
        return want
    same = {a.id: a for a in db.scalars(select(YouTubeAccount)) if a.client_id == account.client_id}
    limit = min(max(1, int(a.daily_upload_limit or 100)) for a in same.values()) if same else 100
    straight = normal = 0
    for cam in db.scalars(select(Camera).where(Camera.archive_enabled.is_(True))):
        if cam.yt_account_id in same:
            straight, normal = (straight + 1, normal) if cam.upload_only else (straight, normal + 1)
    room = limit * 0.9 - normal * PARTS_OF_A_NORMAL_DAY  # some room for tries that fail
    for hours in UPLOAD_HOURS:
        if hours >= want and straight * 24 / hours <= room:
            return hours
    return UPLOAD_HOURS[-1]


def plan_new_clips(settings: Settings, now: datetime | None = None) -> int:
    """Queue finished clips of cameras without a local copy, and clips that a queued day of
    Coeus's other cameras missed (say, after switching a camera over). Returns new parts."""
    now = (now or datetime.now(ZoneInfo(settings.timezone))).replace(tzinfo=None)
    n = 0
    with session_scope() as db:
        settle = float(ss.get(db, "archive.settle_minutes")) * 60
        cams = [(c.recording_folder, bool(c.upload_only), upload_hours(
            db, db.get(YouTubeAccount, c.yt_account_id))) for c in db.scalars(select(Camera).where(
                Camera.source == "coeus", Camera.archive_enabled.is_(True),
                Camera.yt_account_id.is_not(None))) if c.recording_folder]
    for folder, straight, hours in cams:
        try:
            n += _plan_camera(settings, folder, straight, hours, settle, now)
        except Exception:  # noqa: BLE001 - one bad folder must not stop the others
            log.exception("could not plan %s", folder)
    return n


def _plan_camera(settings: Settings, folder: str, straight: bool, hours: int, settle: float,
                 now: datetime) -> int:
    with session_scope() as db:
        jobs = _jobs_of(db, folder)
        known = {p for j in jobs for p in _paths(j)}
        planned_days = {j.day for j in jobs}
    groups: dict[tuple[date, int], list[Segment]] = defaultdict(list)
    for seg in scan_segments(settings.own_recordings_dir, folder, None, settle):
        if str(seg.path) in known:
            continue
        slot = seg.local_start.hour // hours if straight else 0
        size = timedelta(hours=hours) if straight else timedelta(days=1)
        ends = datetime.combine(seg.day, datetime.min.time()) + size * (slot + 1)
        if now < ends + timedelta(seconds=CLIP_SECONDS + settle):
            continue  # more is still coming for this part
        if straight or seg.day.isoformat() in planned_days:
            groups[seg.day, slot].append(seg)
    n = 0
    for (day, slot), segs in sorted(groups.items()):
        durations = mg.estimate_durations(segs, settings.ffprobe)
        formats = [mg.probe_format(s.path, settings.ffprobe) for s in segs]
        with session_scope() as db:
            parts = mg.plan_parts(segs, durations, formats=formats,
                                  max_part_seconds=float(ss.get(db, "archive.max_part_hours"))
                                  * 3600, gap_seconds=float(ss.get(db, "archive.gap_minutes")) * 60)
            used = {j.part: j for j in _jobs_of(db, folder) if j.day == day.isoformat()}
            total = 24 // hours if straight else max((j.parts for j in used.values()), default=1)
            for part in parts:
                number = slot + 1 if straight and slot + 1 not in used else max(
                    total, *used, 0) + 1
                job = ArchiveJob(camera_folder=folder, day=day.isoformat(), part=number,
                                 parts=max(total, number), duration_s=part.duration, error="",
                                 status="pending", gaps=[list(g) for g in part.gaps],
                                 segments=[{"path": s.path, "start": s.start,
                                            "duration": s.duration} for s in part.segments])
                db.add(job)
                used[number] = job
                n += 1
    return n


# --- Space --------------------------------------------------------------------------------

@dataclass
class Space:
    cameras: list[str]
    used: int
    limit: int
    free: int
    spare: int  # must stay free, or a part can't be joined
    oldest: datetime | None  # start of the oldest file still here
    hours: int
    waiting_reason: str = ""

    @property
    def share(self) -> float:
        return self.used / self.limit if self.limit else 0.0

    @property
    def full(self) -> bool:
        return self.used >= self.limit or self.free < self.spare

    @property
    def late(self) -> bool:
        age = datetime.now(timezone.utc) - self.oldest if self.oldest else timedelta()
        return age > timedelta(hours=24 + 2 * self.hours)


def space(db: Session, settings: Settings) -> Space | None:
    """What cameras without a local copy take up while they wait for YouTube."""
    cams = [c for c in db.scalars(select(Camera).where(Camera.upload_only.is_(True)))
            if c.recording_folder]
    if not cams:
        return None
    folders = [settings.own_recordings_dir / c.recording_folder for c in cams]
    starts = [i["utc_start"] for f in folders for p in f.glob("*.mp4")
              if (i := parse_segment_name(p.name))]
    accounts = [db.get(YouTubeAccount, c.yt_account_id) if c.yt_account_id else None for c in cams]
    try:
        free = shutil.disk_usage(settings.data_dir).free
    except OSError:
        free = 0
    hours = max(upload_hours(db, a) for a in accounts)
    used, spare = space_used(folders, hours)
    return Space([c.name for c in cams], used, limit_bytes(db), free, spare,
                 min(starts, default=None), hours,
                 next((why for a in accounts if (why := archive.account_unavailable(db, a))), ""))


def limit_bytes(db: Session) -> int:
    return int(max(1.0, float(ss.get(db, "recorder.max_gb") or 50)) * GB)


def check_space(settings: Settings) -> None:
    """Tell the owner before footage is lost because uploads don't keep up."""
    with session_scope() as db:
        s = space(db, settings)
    if s is None or not (s.full or s.late or s.share >= 0.8):
        for key in ("behind", "behind:full"):
            notify.solved(key)
        return
    size = (f"{s.used / GB:.1f} GB of the {s.limit / GB:.0f} GB they may use"
            + (f", and the disk has only {s.free / GB:.1f} GB left" if s.free < s.spare else ""))
    why = f"\nWhat holds it up: {s.waiting_reason}." if s.waiting_reason else ""
    if s.full:
        notify.problem(settings, "behind:full", "recording has stopped: no room left",
                       f"{', '.join(s.cameras)} keep no local copy, and what is still waiting for "
                       f"YouTube takes {size}. Coeus doesn't delete footage that isn't uploaded, so "
                       f"it records nothing new until there is room.{why}\n\nFix the uploads on "
                       "Backup > Queue, or allow more space in Settings.")
    else:
        notify.problem(settings, "behind", "uploads are falling behind",
                       f"{', '.join(s.cameras)} keep no local copy, and what is still waiting for "
                       f"YouTube takes {size}. When that is full, recording stops.{why}")


def measure_pictures(settings: Settings) -> None:
    """The picture size of videos that an older version uploaded, while a file is still here."""
    with session_scope() as db:
        todo = [(j.id, p) for j in db.scalars(select(ArchiveJob).where(
            ArchiveJob.status == "done", ArchiveJob.picture == "").order_by(
            ArchiveJob.id.desc()).limit(20)) if (p := next(iter(_paths(j)), ""))]
    for job_id, path in todo:
        archive._set(job_id, picture=mg.probe_picture(Path(path), settings.ffprobe) or "?")


def cycle(settings: Settings) -> None:
    """Every few minutes. Uploads can take hours, so they run on their own thread."""
    if not _cycle_lock.acquire(blocking=False):
        return
    try:
        for step in (confirm_uploads, delete_uploaded, check_space, measure_pictures):
            try:
                step(settings)
            except Exception:  # noqa: BLE001 - one step must not stop the next
                log.exception("%s failed", step.__name__)
        if plan_new_clips(settings):
            threading.Thread(target=archive.run_worker, args=(settings,), daemon=True).start()
    finally:
        _cycle_lock.release()
