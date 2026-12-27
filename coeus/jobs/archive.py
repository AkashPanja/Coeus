"""Daily archive jobs: plan -> merge (lossless) -> upload to YouTube."""
from __future__ import annotations

import logging
import shutil
import threading
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.orm import Session

from coeus import notify
from coeus import settings_store as ss
from coeus.config import Settings
from coeus.db import session_scope
from coeus.models import ArchiveJob, Camera, Event, YouTubeAccount
from coeus.recordings.library import library_root
from coeus.recordings import merge as mg
from coeus.recordings.synology import days_on_disk, list_camera_folders, scan_segments
from coeus.youtube import names
from coeus.youtube import uploader as yt

log = logging.getLogger(__name__)
PACIFIC = ZoneInfo("America/Los_Angeles")  # YouTube quota resets at midnight Pacific
_worker_lock = threading.Lock()
RETRY_GROWTH = (1, 3, 6, 18, 36)  # times the chosen wait, after the 1st, 2nd, ... failed try
MAX_WAIT_MINUTES = 24 * 60
# What the running job is doing: {job id: {"step", "pct", "left" in seconds or None}}. Only in
# memory: after a restart the step starts over, or goes on where YouTube has got to.
PROGRESS: dict[int, dict] = {}
CATCH_UP_DAYS = 14  # how far back to look for days missed while Coeus was off


def recordings_root(db: Session, settings: Settings) -> Path:
    return library_root(settings.recordings_dir, str(ss.get(db, "library.root") or ""))


def root_for(db: Session, settings: Settings, folder: str) -> Path:
    """The folder that holds this camera folder: Coeus's own recordings or the NAS share."""
    cam = db.scalar(select(Camera).where(Camera.recording_folder == folder))
    if cam is not None and cam.source == "coeus":
        return settings.own_recordings_dir
    return recordings_root(db, settings)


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
    segs = scan_segments(root_for(db, settings, camera_folder), camera_folder, day,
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
        share = recordings_root(db, settings)
        folders = {c.recording_folder: root_for(db, settings, c.recording_folder)
                   for c in db.scalars(select(Camera).where(Camera.archive_enabled.is_(True)))
                   if c.recording_folder and not c.upload_only}  # those: coeus/jobs/keep.py
        settle = float(ss.get(db, "archive.settle_minutes")) * 60
    if share in folders.values() and not list_camera_folders(share):
        log.warning("no camera folders in %s (share not mounted?); will try again", share)
        return 0, False
    for folder, root in folders.items():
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
    """After a restart: merges start over, uploads resume.

    Joins that an earlier version gave up on because of the camera's sound (it copied G.711
    into MP4, which can't hold it) get fresh tries.
    """
    with session_scope() as db:
        for job in db.scalars(select(ArchiveJob).where(
                ArchiveJob.status.in_(("merging", "uploading")))):
            job.status = "pending" if job.status == "merging" else "merged"
        for job in db.scalars(select(ArchiveJob).where(
                ArchiveJob.status.in_(("pending", "failed")),
                ArchiveJob.error.contains("Could not find tag for codec"))):
            job.status, job.error, job.failures, job.next_try_at = "pending", "", 0, None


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


def is_public(db: Session, folder: str) -> bool:
    """Whether new uploads of this folder are public: only if every camera using it says so."""
    cams = db.scalars(select(Camera).where(Camera.recording_folder == folder)).all()
    return bool(cams) and all(c.yt_public is True for c in cams)


def _settle_visibility(service, folder: str, video_id: str, asked_public: bool) -> tuple[str, str]:
    """(what YouTube says the video is, what the owner should know about it).

    Someone may have switched the camera back to private during a long upload: then the video
    is made private too.
    """
    with session_scope() as db:
        public = asked_public and is_public(db, folder)
    now = ""
    try:
        now = yt.video_visibility(service, video_id)
        if not public and now != "private":
            yt.make_private(service, video_id)
            now = yt.video_visibility(service, video_id)
    except Exception as err:  # noqa: BLE001 - the video is up; never fall into a new upload
        log.warning("could not check who can see video %s: %s", video_id, err)
    if public and now == "public":
        return now, ""
    if public:
        return now, (f"YouTube kept this video {now}, although the camera is set to public" if now
                     else "YouTube didn't say whether this video is public")
    if now == "private" or (not now and not asked_public):
        return now, ""
    return now, "this video should be private: change it in YouTube Studio"


def max_tries(db: Session) -> int:
    return max(1, min(20, int(ss.get(db, "archive.max_tries") or 3)))


def _wait_minutes(db: Session, failures: int) -> int:
    first = max(1, int(ss.get(db, "archive.retry_minutes") or 10))
    grow = RETRY_GROWTH[min(failures, len(RETRY_GROWTH)) - 1] if ss.get(
        db, "archive.retry_longer") else 1
    return min(first * grow, max(first, MAX_WAIT_MINUTES))


def _track(job_id: int, step: str):
    """A callback that takes the share done (0 to 1) and keeps PROGRESS up to date."""
    began, first = time.monotonic(), None

    def report(share: float) -> None:
        nonlocal first
        share = max(0.0, min(1.0, share))
        first = share if first is None else first  # a resumed upload doesn't start at 0
        spent, done = time.monotonic() - began, share - first
        left = spent * (1 - share) / done if done > 0.01 and spent > 5 else None
        PROGRESS[job_id] = {"step": step, "pct": round(share * 100, 1),
                            "left": None if left is None else int(left)}
    PROGRESS[job_id] = {"step": step, "pct": 0.0, "left": None}
    return report


def video_title(db: Session, job: ArchiveJob, cam: Camera | None, start: str, end: str) -> str:
    """The title for this part. No other video in the queue or on YouTube has the same one."""
    defaults = {k: ss.get(db, k) for k in ("names.prefix", "names.date_format", "names.pattern")}
    others = [(names.style_of(c, defaults), c.name) for c in db.scalars(select(Camera))
              if cam is not None and c.id != cam.id]
    video = names.Video(cam.name if cam else job.camera_folder, date.fromisoformat(job.day),
                        job.part, job.parts, start, end)
    title, _ = names.title(names.style_of(cam, defaults), video, others)
    if db.scalar(select(ArchiveJob.id).where(ArchiveJob.title == title,
                                             ArchiveJob.id != job.id).limit(1)):
        title = names.with_mark(title, f"#{job.id}")
    return title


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
        what = job_name(job)
    try:
        good, bad = mg.validate_segments(segs, settings.ffprobe)
        if not good:
            raise RuntimeError("no playable segments")
        notes = []
        mg.merge(good, out, settings.ffmpeg, settings.ffprobe, notes,
                 on_progress=_track(job_id, "merging"))
        # From here on the job describes what the video really holds, so chapters and the
        # timeline stay right when an unreadable file was left out.
        with session_scope() as db:
            gap_s = float(ss.get(db, "archive.gap_minutes")) * 60
        if bad:
            notes.append(f"skipped {len(bad)} unreadable segment(s): "
                         f"{', '.join(Path(b).name for b in bad)}")
        _set(job_id, status="merged", output_path=str(out), error="; ".join(notes),
             segments=[{"path": s.path, "start": s.start, "duration": s.duration} for s in good],
             gaps=[list(g) for g in mg.find_gaps(good, gap_s)], skipped=bad or None,
             failures=0, next_try_at=None, picture=mg.probe_picture(out, settings.ffprobe),
             duration_s=mg.probe_duration(out, settings.ffprobe) or sum(s.duration for s in good))
    except Exception as err:  # noqa: BLE001
        log.exception("merge failed for job %s", job_id)
        tries, limit = _count_failure(job_id, "pending", f"joining the files failed: {err}")
        if tries >= limit:
            _set(job_id, status="failed", next_try_at=None)
            notify.problem(settings, f"merge:{job_id}", f"{what} can't be prepared for backup",
                           f"Coeus tried {tries} times to join the files and stopped.\n"
                           f"Reason: {err}\n\nThe recordings themselves are untouched. Press "
                           "Try again on Backup > Queue once the reason is dealt with.")
    finally:
        PROGRESS.pop(job_id, None)


def job_name(job: ArchiveJob) -> str:
    part = f", part {job.part} of {job.parts}" if job.parts > 1 else ""
    return f"{job.camera_folder}, {job.day}{part}"


def _count_failure(job_id: int, status: str, why: str) -> tuple[int, int]:
    """Put the job back in the queue for a later try.

    Returns (failed tries in a row, tries before the owner is told).
    """
    with session_scope() as db:
        job = db.get(ArchiveJob, job_id)
        limit = max_tries(db)
        if job is None:
            return 0, limit
        job.failures = (job.failures or 0) + 1
        wait = _wait_minutes(db, job.failures)
        job.next_try_at = datetime.now(timezone.utc) + timedelta(minutes=wait)
        job.status, job.error = status, f"try {job.failures} failed: {why}"[:500]
        return job.failures, limit


def upload_job(settings: Settings, job_id: int) -> str:
    """Upload one merged part.

    Returns "done", "unavailable" (its account can't take it now) or "retry" (it failed and
    stays queued; the owner gets an email after the chosen number of tries).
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
        account_name, what = acct.name, job_name(job)
        category = ss.get(db, "youtube.category_id") or "22"
        keep = ss.get(db, "archive.keep_merged")
        segs, gaps = job_segments(job)
        camera_name = cam.name if cam else job.camera_folder
        start = segs[0].start_dt if segs else None
        end = (segs[-1].start_dt + timedelta(seconds=segs[-1].duration)) if segs else None
        title = job.title = video_title(db, job, cam, start.strftime("%H:%M") if start else "",
                                        end.strftime("%H:%M") if end else "")
        desc = yt.build_description(camera_name, job.day, job.part, job.parts,
                                    mg.chapters(segs), gaps, mg.fmt_ts)
        public = is_public(db, job.camera_folder)
        folder = job.camera_folder
        if public != bool(job.asked_public):  # an upload begun the other way starts afresh
            job.asked_public, job.upload_session_uri = public, ""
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
        video_id = yt.upload_video(service, output, title, desc,
                                   "public" if public else "private", category, resume_uri,
                                   on_session=lambda uri: _set(job_id, upload_session_uri=uri),
                                   on_progress=_track(job_id, "uploading"))
        visibility, seen = _settle_visibility(service, folder, video_id, public)
        if "should be private" in seen:
            notify.problem(settings, f"visibility:{job_id}", f"{what} may be public on YouTube",
                           "The camera was switched to private while this video was uploading, and "
                           "Coeus couldn't make the video private.\nOpen YouTube Studio and set it "
                           "to private there.")
        note, quota_hit = "", False
        try:
            add_to_camera_playlist(service, cam_id, account_id, camera_name, playlist, video_id)
        except yt.QuotaExceeded:
            # The video is already up: never fall through to the re-upload path.
            note, quota_hit = "uploaded; not added to the playlist (quota ran out)", True
        except Exception as err:  # noqa: BLE001
            log.warning("playlist step failed: %s", err)
            note = f"uploaded, but adding to the playlist failed: {err}"[:500]
        _set(job_id, status="done", video_id=video_id, upload_session_uri="",
             visibility=visibility, error="; ".join(filter(None, (seen, note))),
             failures=0, next_try_at=None, uploaded_at=datetime.now(timezone.utc),
             uploaded_to=account_id, confirmed="", cleaned=False)
        notify.solved(f"upload:{account_id}")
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
    except Exception as err:  # noqa: BLE001
        signed_out = isinstance(err, yt.NotConnected)
        log.warning("upload of job %s failed: %s", job_id, err)
        tries, limit = _count_failure(job_id, "merged", str(err) or type(err).__name__)
        if tries < limit:
            return "retry"
        with session_scope() as db:
            stop = ss.get(db, "archive.after_tries") == "stop" and not signed_out
        if stop:
            _set(job_id, status="failed", next_try_at=None)
        if signed_out:  # more tries are pointless until someone signs in again
            with session_scope() as db:
                a = db.get(YouTubeAccount, account_id)
                if a:
                    a.auth_error = str(err)[:500]
        fix = (f"Google no longer accepts the sign-in for “{account_name}”. Reconnect it on the "
               "YouTube accounts page." if signed_out else
               "It waits until you press Try again on Backup > Queue." if stop else
               "Coeus keeps trying every few hours.")
        notify.problem(settings, f"upload:{account_id}", f"{what} isn't backed up to YouTube",
                       f"Coeus tried {tries} times and couldn't upload {what} to the YouTube "
                       f"account “{account_name}”.\nReason: {err}\n\n{fix} The video stays in "
                       "the queue" + ("." if stop else
                                      " and uploads as soon as the problem is fixed."))
        return "retry"
    finally:
        PROGRESS.pop(job_id, None)


def retry_waiting(db: Session, account: YouTubeAccount) -> None:
    """The account works again: its waiting parts go on the next run, not hours later."""
    for job in db.scalars(select(ArchiveJob).where(ArchiveJob.status == "merged")):
        if (_job_account(db, job)[1] or None) is account:
            job.failures, job.next_try_at = 0, None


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
    now = datetime.now(timezone.utc)
    # An account with a part that keeps failing gets no more parts prepared, so merged files
    # (several GB each) don't pile up behind it.
    stuck = {acct.id for j in db.scalars(select(ArchiveJob).where(
        ArchiveJob.status == "merged", ArchiveJob.failures > 0))
        if (acct := _job_account(db, j)[1])} if status == "pending" else set()
    # Cameras without a local copy go first: their footage has the least room to wait.
    hurry = set(db.scalars(select(Camera.recording_folder).where(Camera.upload_only.is_(True))))
    for job in sorted(db.scalars(select(ArchiveJob).where(ArchiveJob.status == status)),
                      key=lambda j: (j.camera_folder not in hurry, j.day, j.part)):
        due = job.next_try_at
        if due and (due if due.tzinfo else due.replace(tzinfo=timezone.utc)) > now:
            continue
        _, acct = _job_account(db, job)
        if acct and acct.id in stuck:
            continue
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
            _try_uploads(settings)  # finish already-merged parts first
            with session_scope() as db:
                job_id = _next_job(db, "pending")
            if job_id is None:
                break
            merge_job(settings, job_id)
            with session_scope() as db:
                job = db.get(ArchiveJob, job_id)  # may have been removed meanwhile
                merged = job is not None and job.status == "merged"
            if merged:
                upload_job(settings, job_id)  # right away, so merged files don't pile up
    finally:
        _worker_lock.release()


def _try_uploads(settings: Settings) -> None:
    """Upload every merged part whose account can take it."""
    tried: set[int] = set()
    while True:
        with session_scope() as db:
            job_id = _next_job(db, "merged")
        if job_id is None or job_id in tried:
            return
        tried.add(job_id)
        upload_job(settings, job_id)


def footage_at_risk(db: Session, settings: Settings, today: date) -> list[str]:
    """Days still waiting for backup that the NAS is likely to delete next.

    Surveillance Station deletes the oldest footage first, by its own rules, and Coeus can't
    stop it. So a day that has waited over two days and is among the two oldest days left in
    its folder is in danger.
    """
    waiting: dict[str, set[str]] = {}
    for job in db.scalars(select(ArchiveJob).where(ArchiveJob.status.not_in(
            ("done", "cancelled")))):
        if date.fromisoformat(job.day) < today - timedelta(days=2):
            waiting.setdefault(job.camera_folder, set()).add(job.day)
    risky = []
    # Coeus's own recordings are only in danger when they are deleted by age alone.
    safe = set() if ss.get(db, "recorder.delete_rule") == "age" else set(db.scalars(
        select(Camera.recording_folder).where(Camera.source == "coeus")))
    for folder, days in waiting.items():
        if folder in safe:
            continue
        on_disk = days_on_disk(root_for(db, settings, folder), folder)
        oldest = [d.isoformat() for d in on_disk[:2]]
        risky += [f"{folder}, {d}" for d in sorted(days) if d in oldest]
    return risky


def check_backup(settings: Settings, now: datetime | None = None) -> None:
    """Daily look at footage that might be lost; mails the owner if there is any."""
    now = now or datetime.now(ZoneInfo(settings.timezone))
    yesterday = now.date() - timedelta(days=1)
    with session_scope() as db:
        risky = footage_at_risk(db, settings, now.date())
        silent = []
        for cam in db.scalars(select(Camera).where(Camera.archive_enabled.is_(True))):
            on_disk = days_on_disk(root_for(db, settings, cam.recording_folder),
                                   cam.recording_folder) if cam.recording_folder else []
            if cam.upload_only:  # its files are gone once uploaded, so ask the queue as well
                on_disk = on_disk + [date.fromisoformat(d) for d in db.scalars(
                    select(ArchiveJob.day).where(
                        ArchiveJob.camera_folder == cam.recording_folder))]
            if on_disk and yesterday not in on_disk:
                silent.append(cam.name)
    if risky:
        notify.problem(settings, "risk", "some footage may be deleted before it is backed up",
                       "These days are not on YouTube yet, and they are the oldest ones on the "
                       "NAS, so Surveillance Station will likely delete them next:\n\n"
                       + "\n".join(f"- {r}" for r in risky)
                       + "\n\nTo keep them, give Surveillance Station more space or more days, "
                         "or fix what is holding up the Backup page.")
    for name in silent:
        notify.problem(settings, f"silent:{name}", f"{name} recorded nothing on {yesterday}",
                       f"There are no recordings from {name} for {yesterday}. The camera or its "
                       "recording schedule may be off.")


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
