"""Index of recorded files: which moments of which camera are on disk, and in which file.

The timeline asks for whole days at once. Reading names and dates off the disk is quick;
measuring a file's length with ffprobe is not, so a new file starts with an estimate (it was
last written when it ended) and is measured in the background.
"""
from __future__ import annotations

import logging
import threading
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from coeus.db import session_scope
from coeus.models import Clip
from coeus.recordings import merge as mg
from coeus.recordings.synology import scan_segments

log = logging.getLogger(__name__)
MAX_CLIP_SECONDS = 4 * 3600
_measuring = threading.Lock()


def day_bounds(day: date, tz: ZoneInfo) -> tuple[float, float]:
    start = datetime.combine(day, datetime.min.time(), tzinfo=tz)
    end = datetime.combine(day + timedelta(days=1), datetime.min.time(), tzinfo=tz)
    return start.timestamp(), end.timestamp()


def sync_day(db: Session, root: Path, folder: str, day: date, tz: ZoneInfo,
             settle_seconds: float) -> None:
    """Bring the index in line with what is on disk for one camera and day."""
    segs = scan_segments(root, folder, day, settle_seconds)
    cam_dir = root / folder
    seen: dict[str, tuple] = {}
    for i, s in enumerate(segs):
        start = s.utc_start.timestamp()
        length = s.mtime - start
        if i + 1 < len(segs):  # it can't run past the next file by much
            length = min(length, segs[i + 1].utc_start.timestamp() - start)
        if not 0 < length <= MAX_CLIP_SECONDS:
            length = 0.0
        seen[s.path.relative_to(cam_dir).as_posix()] = (start, length, s.size, s.mtime)
    lo, hi = day_bounds(day, tz)
    have = {c.name: c for c in db.scalars(select(Clip).where(
        Clip.folder == folder, or_(Clip.start.between(lo, hi - 0.001),
                                   Clip.name.in_(list(seen)))))}
    for name, clip in have.items():
        if name not in seen:
            db.delete(clip)  # the NAS deleted the file
    for name, (start, length, size, mtime) in seen.items():
        clip = have.get(name)
        if clip is None:
            db.add(Clip(folder=folder, name=name, start=start, duration=length, size=size,
                        mtime=mtime))
        elif clip.size != size or clip.mtime != mtime:
            clip.size, clip.mtime, clip.duration, clip.measured = size, mtime, length, False
    db.flush()


def clips_between(db: Session, folder: str, start: float, end: float) -> list[Clip]:
    return list(db.scalars(select(Clip).where(
        Clip.folder == folder, Clip.start < end, Clip.start + Clip.duration > start,
        Clip.duration > 0).order_by(Clip.start)))


def measure_later(roots: dict[str, Path], ffprobe: str) -> None:
    """Replace estimated lengths by measured ones, off the request."""
    if _measuring.locked():
        return
    threading.Thread(target=_measure, args=(roots, ffprobe), daemon=True).start()


def _measure(roots: dict[str, Path], ffprobe: str) -> None:
    if not _measuring.acquire(blocking=False):
        return
    try:
        while True:
            with session_scope() as db:
                clip = db.scalar(select(Clip).where(Clip.measured.is_(False),
                                                    Clip.folder.in_(roots))
                                 .order_by(Clip.start.desc()).limit(1))
                if clip is None:
                    return
                cid, path = clip.id, roots[clip.folder] / clip.folder / clip.name
            length = mg.probe_duration(path, ffprobe)
            with session_scope() as db:
                clip = db.get(Clip, cid)
                if clip:
                    # An unreadable file counts as a gap.
                    clip.duration, clip.measured = length or 0.0, True
    except Exception:  # noqa: BLE001
        log.exception("measuring clips failed")
    finally:
        _measuring.release()


def file_of(root: Path, clip: Clip) -> Path | None:
    """The clip's file, if it is still there and really inside its camera folder."""
    base = (root / clip.folder).resolve()
    path = (base / clip.name).resolve()
    return path if base in path.parents and path.is_file() else None
