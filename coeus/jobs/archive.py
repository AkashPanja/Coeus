"""Daily archive jobs: plan -> merge (lossless) -> upload to YouTube."""
from __future__ import annotations

import logging
import shutil
import threading
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.orm import Session

from coeus import settings_store as ss
from coeus.config import Settings
from coeus.db import session_scope
from coeus.models import ArchiveJob, Camera, Event, YouTubeAccount
from coeus.recordings.library import library_root
from coeus.recordings import merge as mg
from coeus.recordings.synology import list_camera_folders, scan_segments
from coeus.youtube import uploader as yt

log = logging.getLogger(__name__)
PACIFIC = ZoneInfo("America/Los_Angeles")  # YouTube quota resets at midnight Pacific
_worker_lock = threading.Lock()
CATCH_UP_DAYS = 14  # how far back to look for days missed while Coeus was off


def recordings_root(db: Session, settings: Settings) -> Path:
    return library_root(settings.recordings_dir, str(ss.get(db, "library.root") or ""))


def plan_day(db: Session, settings: Settings, camera_folder: str, day: date,
             probe: bool = True, replace: bool = False) -> list[ArchiveJob]:
    """Create (idempotently) one ArchiveJob per part for a camera/day."""
    existing = db.scalars(select(ArchiveJob).where(ArchiveJob.camera_folder == camera_folder,
                                                   ArchiveJob.day == day.isoformat())).all()
    if existing and not replace:
        return list(existing)
    if replace:
        for j in existing:
            if j.status in ("done", "uploading", "merging"):
                raise ValueError(f"part {j.part} is {j.status}; cannot re-plan")
            db.delete(j)
        db.flush()
    segs = scan_segments(recordings_root(db, settings), camera_folder, day,
                         settle_seconds=float(ss.get(db, "archive.settle_minutes")) * 60)
    if not segs:
        return []
    durations = mg.estimate_durations(segs, settings.ffprobe if probe else None)
    formats = [mg.probe_format(s.path, settings.ffprobe) for s in segs] if probe else None
    parts = mg.plan_parts(segs, durations,
                          max_part_seconds=float(ss.get(db, "archive.max_part_hours")) * 3600,
                          gap_seconds=float(ss.get(db, "archive.gap_minutes")) * 60,
                          split_on_gaps=bool(ss.get(db, "archive.split_on_gaps")),
                          formats=formats)
    jobs = []
    for part in parts:
        job = ArchiveJob(camera_folder=camera_folder, day=day.isoformat(), part=part.index,
                         parts=len(parts), duration_s=part.duration,
                         segments=[{"path": s.path, "start": s.start, "duration": s.duration}
                                   for s in part.segments],
                         gaps=[list(g) for g in part.gaps], error="", status="pending")
        db.add(job)
        jobs.append(job)
    db.flush()
    return jobs


def job_segments(job: ArchiveJob) -> tuple[list[mg.PlannedSegment], list]:
    segs = [mg.PlannedSegment(i["path"], i["start"], i["duration"]) for i in job.segments or []]
    return segs, job.gaps or []


def _plan_all_cameras(settings: Settings, day: date) -> tuple[int, bool]:
    """Queue `day` for every archived camera. Returns (parts, whether the day is complete)."""
    n, complete = 0, True
    with session_scope() as db:
        root = recordings_root(db, settings)
        folders = [c.recording_folder for c in db.scalars(
            select(Camera).where(Camera.archive_enabled.is_(True))) if c.recording_folder]
        settle = float(ss.get(db, "archive.settle_minutes")) * 60
    if folders and not list_camera_folders(root):
        log.warning("no camera folders in %s (share not mounted?); will try again", root)
        return 0, False
    for folder in folders:
        try:
            if len(scan_segments(root, folder, day, settle)) != len(
                    scan_segments(root, folder, day, 0)):
                complete = False  # its last file is still being written
                continue
            with session_scope() as db:
                n += len(plan_day(db, settings, folder, day))
        except Exception:  # noqa: BLE001 - one bad folder must not stop the others
            log.exception("could not plan %s for %s", folder, day)
    return n, complete


def plan_due(settings: Settings, now: datetime | None = None) -> int:
    """Queue every finished day that has not been planned yet, up to CATCH_UP_DAYS back.

    A day is due once the daily run time has passed on the day after it, so a night when
    Coeus (or the NAS) was off is picked up on the next call.
    """
    now = now or datetime.now(ZoneInfo(settings.timezone))
    with session_scope() as db:
        hh, mm = (int(x) for x in str(ss.get(db, "archive.schedule_time") or "01:30").split(":"))
        last = str(ss.get(db, "archive.last_planned_day") or "")
    due = now.date() - timedelta(days=1 if (now.hour, now.minute) >= (hh, mm) else 2)
    day = date.fromisoformat(last) + timedelta(days=1) if last else due
    day = max(day, due - timedelta(days=CATCH_UP_DAYS - 1))
    total = 0
    while day <= due:
        n, complete = _plan_all_cameras(settings, day)
        total += n
        if not complete:
            break
        log.info("planned %d archive parts for %s", n, day)
        with session_scope() as db:
            ss.set_(db, "archive.last_planned_day", day.isoformat())
        day += timedelta(days=1)
    return total


def recover_interrupted() -> None:
    """After a restart: merges start over, uploads resume."""
    with session_scope() as db:
        for job in db.scalars(select(ArchiveJob).where(
                ArchiveJob.status.in_(("merging", "uploading")))):
            job.status = "pending" if job.status == "merging" else "merged"


# --- Quota (per Google Cloud project = per OAuth client id) ----------------------------

def _today_pt() -> str:
    return datetime.now(PACIFIC).date().isoformat()


def quota_state(db: Session, account: YouTubeAccount) -> tuple[bool, int, int]:
    """(blocked, uploads_today, daily_limit) for the project the account belongs to."""
    entry = (ss.get(db, "youtube.quota") or {}).get(account.client_id, {})
    until = entry.get("blocked_until")
    blocked = bool(until and datetime.fromisoformat(until) > datetime.now(timezone.utc))
    count = entry.get("count", 0) if entry.get("date") == _today_pt() else 0
    return blocked, count, max(1, int(account.daily_upload_limit or 6))


def _update_quota(db: Session, client_id: str, bump: bool = False, block: bool = False) -> None:
    quota = dict(ss.get(db, "youtube.quota") or {})
    entry = dict(quota.get(client_id, {}))
    if entry.get("date") != _today_pt():
        entry = {"date": _today_pt(), "count": 0, "blocked_until": entry.get("blocked_until")}
    if bump:
        entry["count"] = entry.get("count", 0) + 1
    if block:
        now_pt = datetime.now(PACIFIC)
        reset = datetime.combine(now_pt.date() + timedelta(days=1), datetime.min.time(),
                                 tzinfo=PACIFIC) + timedelta(minutes=5)
        entry["blocked_until"] = reset.astimezone(timezone.utc).isoformat()
    quota[client_id] = entry
    ss.set_(db, "youtube.quota", quota)


def account_unavailable(db: Session, account: YouTubeAccount | None) -> str:
    """Why uploads for this account can't happen now ('' if they can)."""
    if account is None:
        return "no YouTube account selected for this camera"
    if not account.connected:
        return f"YouTube account “{account.name}” is not connected"
    if account.auth_error:
        return f"Google signed “{account.name}” out: reconnect it on the YouTube accounts page"
    blocked, count, cap = quota_state(db, account)
    if blocked:
        return f"waiting for YouTube quota reset ({account.name})"
    if count >= cap:
        return f"daily upload limit reached for “{account.name}” ({count}/{cap})"
    return ""


def _job_account(db: Session, job: ArchiveJob) -> tuple[Camera | None, YouTubeAccount | None]:
    cam = db.scalar(select(Camera).where(Camera.recording_folder == job.camera_folder))
    acct = db.get(YouTubeAccount, cam.yt_account_id) if cam and cam.yt_account_id else None
    return cam, acct


def _set(job_id: int, **fields) -> None:
    with session_scope() as db:
        job = db.get(ArchiveJob, job_id)
        if job:
            for k, v in fields.items():
                setattr(job, k, v)


def merge_job(settings: Settings, job_id: int) -> None:
    with session_scope() as db:
        job = db.get(ArchiveJob, job_id)
        assert job is not None
        segs, _ = job_segments(job)
        out = (settings.work_dir / job.camera_folder.replace("/", "_") /
               f"{job.day}-part{job.part}.mp4")
        job.status, job.attempts, job.error = "merging", job.attempts + 1, ""
    try:
        good, bad = mg.validate_segments(segs, settings.ffprobe)
        if not good:
            raise RuntimeError("no playable segments")
        mg.merge(good, out, settings.ffmpeg)
        # From here on the job describes what the video really holds, so chapters and the
        # timeline stay right when an unreadable file was left out.
        with session_scope() as db:
            gap_s = float(ss.get(db, "archive.gap_minutes")) * 60
        note = (f"skipped {len(bad)} unreadable segment(s): "
                f"{', '.join(Path(b).name for b in bad)}") if bad else ""
        _set(job_id, status="merged", output_path=str(out), error=note,
             segments=[{"path": s.path, "start": s.start, "duration": s.duration} for s in good],
             gaps=[list(g) for g in mg.find_gaps(good, gap_s)],
             duration_s=mg.probe_duration(out, settings.ffprobe) or sum(s.duration for s in good))
    except Exception as err:  # noqa: BLE001
        log.exception("merge failed for job %s", job_id)
        _set(job_id, status="failed", error=f"merge: {err}")


def _is_offline(err: Exception) -> bool:
    """Network trouble that will pass, as opposed to a request YouTube turned down."""
    from google.auth.exceptions import TransportError
    from httplib2 import HttpLib2Error
    return isinstance(err, (TransportError, HttpLib2Error, OSError, yt.GaveUp))


def upload_job(settings: Settings, job_id: int) -> str:
    """Upload one merged part.

    Returns "done", "failed", "unavailable" (its account can't upload now) or "offline"
    (nothing can: stop for now, the part stays queued).
    """
    with session_scope() as db:
        job = db.get(ArchiveJob, job_id)
        assert job is not None
        cam, acct = _job_account(db, job)
        why = account_unavailable(db, acct)
        if why:
            job.error = why
            return "unavailable"
        if not Path(job.output_path).exists():
            log.warning("merged file %s is gone; merging again", job.output_path)
            job.status, job.upload_session_uri = "pending", ""
            return "unavailable"
        account_id, client_id, creds = acct.id, acct.client_id, acct.credentials
        category = ss.get(db, "youtube.category_id") or "22"
        keep = ss.get(db, "archive.keep_merged")
        segs, gaps = job_segments(job)
        camera_name = cam.name if cam else job.camera_folder
        start = segs[0].start_dt if segs else None
        end = (segs[-1].start_dt + timedelta(seconds=segs[-1].duration)) if segs else None
        title = yt.render_title(cam.yt_title_template, camera=camera_name, date=job.day,
                                part=job.part, parts=job.parts,
                                start=start.strftime("%H:%M") if start else "",
                                end=end.strftime("%H:%M") if end else "")
        desc = yt.build_description(camera_name, job.day, job.part, job.parts,
                                    mg.chapters(segs), gaps, mg.fmt_ts)
        privacy = "private"  # archives are always private
        cam_id = cam.id
        playlist = cam.yt_playlist_id if cam.yt_playlist_account_id == account_id else ""
        resume_uri, output = job.upload_session_uri, Path(job.output_path)
        job.status, job.error = "uploading", ""

    def save_creds(info: dict) -> None:
        with session_scope() as db2:
            a = db2.get(YouTubeAccount, account_id)
            if a:
                a.credentials = info

    try:
        service = yt.build_service(creds, save_creds)
        video_id = yt.upload_video(service, output, title, desc, privacy, category, resume_uri,
                                   on_session=lambda uri: _set(job_id, upload_session_uri=uri))
        note, quota_hit = "", False
        try:
            add_to_camera_playlist(service, cam_id, account_id, camera_name, playlist, video_id)
        except yt.QuotaExceeded:
            # The video is already up: never fall through to the re-upload path.
            note, quota_hit = "uploaded; not added to the playlist (quota ran out)", True
        except Exception as err:  # noqa: BLE001
            log.warning("playlist step failed: %s", err)
            note = f"uploaded, but adding to the playlist failed: {err}"[:500]
        _set(job_id, status="done", video_id=video_id, upload_session_uri="", error=note)
        with session_scope() as db:
            _update_quota(db, client_id, bump=True, block=quota_hit)
        if keep == "delete":
            output.unlink(missing_ok=True)
        return "done"
    except yt.QuotaExceeded as err:
        log.warning("YouTube quota exceeded: %s", err)
        _set(job_id, status="merged", error="waiting for YouTube quota reset")
        with session_scope() as db:
            _update_quota(db, client_id, block=True)
        return "unavailable"
    except yt.NotConnected as err:
        log.warning("YouTube sign-in no longer works: %s", err)
        with session_scope() as db:
            a = db.get(YouTubeAccount, account_id)
            if a:
                a.auth_error = str(err)[:500]
            _set_waiting(db, job_id, "reconnect the YouTube account to go on")
        return "unavailable"
    except Exception as err:  # noqa: BLE001
        if _is_offline(err):
            log.warning("upload of job %s interrupted: %s", job_id, err)
            _set(job_id, status="merged", error=f"connection problem, will try again: {err}"[:500])
            return "offline"
        log.exception("upload failed for job %s", job_id)
        _set(job_id, status="failed", error=f"upload: {err}")
        return "failed"


def _set_waiting(db: Session, job_id: int, why: str) -> None:
    job = db.get(ArchiveJob, job_id)
    if job:
        job.status, job.error = "merged", why


def cancel_job(db: Session, job: ArchiveJob) -> None:
    """Cancel a waiting job and give back the disk space of its merged file."""
    if job.output_path:
        Path(job.output_path).unlink(missing_ok=True)
    job.status, job.output_path, job.upload_session_uri = "cancelled", "", ""


def add_to_camera_playlist(service, cam_id: int, account_id: int, camera_name: str,
                           playlist: str, video_id: str) -> str:
    """Put the video in the camera's own private playlist, creating it the first time."""
    from googleapiclient.errors import HttpError

    def make() -> str:
        pid = yt.create_playlist(service, f"{camera_name} — Coeus archive",
                                 f"Daily recordings from the {camera_name} camera.")
        with session_scope() as db:
            c = db.get(Camera, cam_id)
            if c:
                c.yt_playlist_id, c.yt_playlist_account_id = pid, account_id
        return pid

    if not playlist:
        playlist = make()
    try:
        yt.add_to_playlist(service, playlist, video_id)
    except HttpError as err:
        if err.resp.status == 404:  # deleted on YouTube: make a fresh one
            playlist = make()
            yt.add_to_playlist(service, playlist, video_id)
        elif err.resp.status == 403 and yt._is_quota_error(err):
            raise yt.QuotaExceeded(str(err)) from err
        else:
            raise
    return playlist


def _next_job(db: Session, status: str) -> int | None:
    """Oldest job in `status` whose camera's YouTube account can upload now.

    Jobs for unavailable accounts are skipped (and get a note), so one exhausted account
    never blocks the others, and nothing is merged that can't be uploaded soon.
    """
    for job in db.scalars(select(ArchiveJob).where(ArchiveJob.status == status)
                          .order_by(ArchiveJob.day, ArchiveJob.part)):
        _, acct = _job_account(db, job)
        why = account_unavailable(db, acct)
        if not why:
            return job.id
        job.error = why
    return None


def run_worker(settings: Settings) -> None:
    """Merge and upload one part at a time (oldest day first)."""
    if not _worker_lock.acquire(blocking=False):
        return
    try:
        while True:
            if not _try_uploads(settings):  # finish already-merged parts first
                break
            with session_scope() as db:
                job_id = _next_job(db, "pending")
            if job_id is None:
                break
            merge_job(settings, job_id)
            with session_scope() as db:
                job = db.get(ArchiveJob, job_id)  # may have been removed meanwhile
                merged = job is not None and job.status == "merged"
            if merged and upload_job(settings, job_id) == "offline":
                break  # don't fill the disk with parts that can't be sent
    finally:
        _worker_lock.release()


def _try_uploads(settings: Settings) -> bool:
    """Upload every merged part whose account can take it. False when there's no connection."""
    tried: set[int] = set()
    while True:
        with session_scope() as db:
            job_id = _next_job(db, "merged")
        if job_id is None or job_id in tried:
            return True
        tried.add(job_id)
        if upload_job(settings, job_id) == "offline":
            return False


def cleanup_events(settings: Settings) -> int:
    with session_scope() as db:
        days = int(ss.get(db, "events.retention_days") or 30)
        cutoff = datetime.now(timezone.utc) - timedelta(days=days)
        old = db.scalars(select(Event).where(Event.ts < cutoff)).all()
        for ev in old:
            for p in (ev.snapshot_path, ev.face_path):
                if p:
                    Path(p).unlink(missing_ok=True)
            db.delete(ev)
    events_root = settings.media_dir / "events"
    for d in events_root.glob("*"):
        if d.is_dir() and not any(d.iterdir()):
            shutil.rmtree(d, ignore_errors=True)
    return len(old)
