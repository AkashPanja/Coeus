"""Plan and execute merges of recording segments with ffmpeg.

The video is always copied. The sound is copied too when an MP4 file can hold it; cameras
often send G.711, G.726 or PCM, which it can't, and that is converted to AAC.
"""
from __future__ import annotations

import json
import logging
import shutil
import subprocess
import tempfile
import threading
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path

from coeus.recordings.synology import Segment

log = logging.getLogger(__name__)

YOUTUBE_MAX_SECONDS = 12 * 3600
COPY_AUDIO = {"aac", "mp3", "ac3", "eac3"}  # fine in an MP4 file as they are
AAC_RATES = (8000, 11025, 12000, 16000, 22050, 24000, 32000, 44100, 48000)


@dataclass
class PlannedSegment:
    path: str
    start: str       # ISO local time
    duration: float  # seconds

    @property
    def start_dt(self) -> datetime:
        return datetime.fromisoformat(self.start)


@dataclass
class Part:
    index: int
    segments: list[PlannedSegment] = field(default_factory=list)
    gaps: list[tuple[str, float]] = field(default_factory=list)  # (after_time, gap_seconds)

    @property
    def duration(self) -> float:
        return sum(s.duration for s in self.segments)


def probe_duration(path: Path, ffprobe: str = "ffprobe", timeout: int = 60) -> float | None:
    try:
        out = subprocess.run(
            [ffprobe, "-v", "error", "-show_entries", "format=duration", "-of", "json", str(path)],
            capture_output=True, text=True, timeout=timeout, check=True,
        ).stdout
        return float(json.loads(out)["format"]["duration"])
    except (subprocess.SubprocessError, KeyError, ValueError, OSError):
        return None


def _streams(path: Path, entries: str, ffprobe: str, timeout: int = 60) -> list[dict] | None:
    try:
        out = subprocess.run(
            [ffprobe, "-v", "error", "-show_entries", f"stream=codec_type,codec_name,{entries}",
             "-of", "json", str(path)],
            capture_output=True, text=True, timeout=timeout, check=True).stdout
        return json.loads(out)["streams"]
    except (subprocess.SubprocessError, KeyError, ValueError, OSError):
        return None


def probe_format(path: Path, ffprobe: str = "ffprobe", timeout: int = 60) -> str | None:
    """What has to match for two files' video to be joined by copying (None: unreadable).

    Sound is left out: merge() evens out differences there.
    """
    streams = _streams(path, "width,height,pix_fmt,time_base", ffprobe, timeout) or []
    for s in streams:
        if s.get("codec_type") == "video":
            return " ".join(str(s.get(k, "")) for k in ("codec_name", "width", "height",
                                                        "pix_fmt", "time_base"))
    return None


def probe_picture(path: Path, ffprobe: str = "ffprobe") -> str:
    """The picture's size as "2560x1440" ("" if unreadable)."""
    for s in _streams(path, "width,height", ffprobe) or []:
        if s.get("codec_type") == "video" and s.get("width"):
            return f"{s['width']}x{s['height']}"
    return ""


@dataclass(frozen=True)
class Sound:
    codec: str
    rate: int
    channels: int


def probe_sound(path: Path, ffprobe: str = "ffprobe") -> Sound | None:
    """The file's first sound track, if it has one."""
    for s in _streams(path, "sample_rate,channels", ffprobe) or []:
        if s.get("codec_type") == "audio":
            return Sound(str(s.get("codec_name") or "unknown"), int(s.get("sample_rate") or 0),
                         int(s.get("channels") or 0))
    return None


def estimate_durations(segments: list[Segment], ffprobe: str | None = "ffprobe",
                       default: float = 1800.0) -> list[float]:
    """ffprobe each segment; fall back to the gap to the next segment's start."""
    durations: list[float] = []
    for i, seg in enumerate(segments):
        d = probe_duration(seg.path, ffprobe) if ffprobe else None
        if d is None or d <= 0:
            if i + 1 < len(segments):
                d = (segments[i + 1].utc_start - seg.utc_start).total_seconds()
                d = d if 0 < d <= 4 * 3600 else default
            else:
                d = default
        durations.append(d)
    return durations


def _greedy(durs: list[float], limit: float) -> list[int]:
    """Indices where a new part starts (always includes 0)."""
    cuts, acc = [0], 0.0
    for i, d in enumerate(durs):
        if i and acc + d > limit:
            cuts.append(i)
            acc = 0.0
        acc += d
    return cuts


def _balanced_cuts(durs: list[float], max_len: float) -> list[int]:
    """Fewest parts that fit max_len, with lengths as even as possible."""
    n = len(_greedy(durs, max_len))
    lo, hi = max(sum(durs) / n, max(durs)), max_len
    for _ in range(40):  # binary-search the smallest limit that still gives n parts
        mid = (lo + hi) / 2
        if len(_greedy(durs, mid)) <= n:
            hi = mid
        else:
            lo = mid
    return _greedy(durs, hi)


def plan_parts(segments: list[Segment], durations: list[float], max_part_seconds: float,
               gap_seconds: float = 120, split_on_gaps: bool = False,
               formats: list[str | None] | None = None) -> list[Part]:
    """Group consecutive segments into evenly sized parts no longer than max_part_seconds.

    `formats` (from probe_format) starts a new part wherever the camera's codec or resolution
    changed, because such files can't be joined without re-encoding.
    """
    if len(segments) != len(durations):
        raise ValueError("segments and durations differ in length")
    max_part_seconds = min(max_part_seconds, YOUTUBE_MAX_SECONDS - 60)
    # 1. Gaps between consecutive segments.
    gaps: list[float] = [0.0]
    for prev, prev_d, seg in zip(segments, durations, segments[1:]):
        gaps.append((seg.local_start - (prev.local_start + timedelta(seconds=prev_d)))
                    .total_seconds())
    # 2. Runs that must not be joined.
    runs: list[list[int]] = [[]]
    fmt: str | None = None  # last known format; unreadable files are dropped at merge time
    for i in range(len(segments)):
        here = formats[i] if formats else None
        changed = here is not None and fmt is not None and here != fmt
        fmt = here or fmt
        if i and (changed or (split_on_gaps and gaps[i] > gap_seconds)):
            runs.append([])
        runs[-1].append(i)
    # 3. Balanced split of each run.
    parts: list[Part] = []
    for run in (r for r in runs if r):
        cuts = _balanced_cuts([durations[i] for i in run], max_part_seconds) + [len(run)]
        for a, b in zip(cuts, cuts[1:]):
            part = Part(index=len(parts) + 1)
            for k, i in enumerate(run[a:b]):
                seg, dur = segments[i], durations[i]
                if k and gaps[i] > gap_seconds:
                    prev_end = segments[i - 1].local_start + timedelta(seconds=durations[i - 1])
                    part.gaps.append((prev_end.isoformat(timespec="seconds"), gaps[i]))
                part.segments.append(PlannedSegment(str(seg.path), seg.local_start.isoformat(),
                                                    dur))
            parts.append(part)
    return parts


def find_gaps(segs: list[PlannedSegment], gap_seconds: float) -> list[tuple[str, float]]:
    """(end of the segment before, seconds missing) for every gap longer than gap_seconds."""
    out = []
    for prev, seg in zip(segs, segs[1:]):
        prev_end = prev.start_dt + timedelta(seconds=prev.duration)
        missing = (seg.start_dt - prev_end).total_seconds()
        if missing > gap_seconds:
            out.append((prev_end.isoformat(timespec="seconds"), missing))
    return out


def chapters(segs: list[PlannedSegment]) -> list[tuple[float, str]]:
    """(offset_seconds, label) for each segment, labelled by wall-clock start."""
    out, offset = [], 0.0
    for s in segs:
        out.append((offset, s.start_dt.strftime("%H:%M:%S")))
        offset += s.duration
    return out


def fmt_ts(seconds: float) -> str:
    seconds = int(seconds)
    h, rem = divmod(seconds, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}"


def write_concat_list(segs: list[PlannedSegment], list_path: Path) -> None:
    def esc(p: str) -> str:
        return p.replace("'", "'\\''")
    # ffmpeg resolves relative entries against the list file's folder, so write absolute paths.
    list_path.write_text("".join(f"file '{esc(str(Path(s.path).resolve()))}'\n" for s in segs),
                         encoding="utf-8")


def check_free_space(out_dir: Path, segs: list[PlannedSegment], margin: float = 1.1) -> None:
    needed = sum(Path(s.path).stat().st_size for s in segs) * margin
    free = shutil.disk_usage(out_dir).free
    if free < needed:
        raise OSError(f"Not enough free space in {out_dir}: need {needed/1e9:.1f} GB, "
                      f"have {free/1e9:.1f} GB")


def _feed_sound(pipe, segs: list[PlannedSegment], sounds: list[Sound | None], rate: int,
                channels: int, ffmpeg: str, ffprobe: str) -> int:
    """Write the sound of every segment to `pipe` as plain samples, each exactly as long as its
    segment: silence where there is none or it can't be read. Returns the segments left silent
    although they have a sound track."""
    frame = 2 * channels
    silence = bytes(frame * rate)  # one second
    lost, end, written = 0, 0.0, 0
    for seg, sound in zip(segs, sounds):
        # Counted from the start of the part, so rounding never adds up.
        end += probe_duration(Path(seg.path), ffprobe) or seg.duration
        left = (round(end * rate) - written) * frame
        written = round(end * rate)
        if sound:
            child = subprocess.Popen(
                [ffmpeg, "-nostdin", "-hide_banner", "-loglevel", "error",
                 "-i", str(Path(seg.path).resolve()), "-map", "0:a:0", "-vn",
                 "-af", "aresample=async=1:first_pts=0", "-ar", str(rate), "-ac", str(channels),
                 "-f", "s16le", "-"], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
            try:
                got = False
                while left and (data := child.stdout.read(min(left, 1 << 16))):
                    pipe.write(data)
                    left -= len(data)
                    got = True
                lost += not got
            finally:
                child.kill()
                child.stdout.close()
                child.wait()
        while left:
            n = min(left, len(silence))
            pipe.write(silence[:n])
            left -= n
    return lost


def _read_progress(pipe, total: float, report) -> None:
    """ffmpeg's -progress lines, as a share of `total` seconds. Always reads to the end."""
    try:
        for line in pipe:
            key, _, value = line.decode(errors="replace").strip().partition("=")
            if key == "out_time_us" and value.isdigit() and total and report:
                report(min(int(value) / 1e6 / total, 1.0))
    except (OSError, ValueError):
        pass


def _join(segs: list[PlannedSegment], list_path: Path, tmp: Path, ffmpeg: str, ffprobe: str,
          sounds: list[Sound | None], how: str, on_progress=None) -> int:
    """One attempt. `how` is what happens to the sound: copy, convert or drop.
    Returns the number of segments whose sound couldn't be read."""
    known = [s for s in sounds if s]
    rate = max((s.rate for s in known), default=0)
    rate = next((r for r in AAC_RATES if r >= rate), AAC_RATES[-1])
    channels = min(max((s.channels for s in known), default=1) or 1, 2)
    cmd = [ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-nostats",
           "-progress", "pipe:1", "-f", "concat", "-safe", "0", "-i", str(list_path)]
    if how == "convert":
        cmd += ["-f", "s16le", "-ar", str(rate), "-ac", str(channels), "-i", "pipe:0",
                "-map", "0:v:0", "-map", "1:a:0", "-c:v", "copy", "-c:a", "aac",
                # The quicker coder takes a third of the time, which counts on a small NAS.
                "-aac_coder", "fast", "-b:a", f"{(32 if rate <= 16000 else 64) * channels}k"]
    elif how == "copy":
        cmd += ["-map", "0:v:0", "-map", "0:a:0", "-c", "copy"]
    else:
        cmd += ["-map", "0:v:0", "-an", "-c", "copy"]
    cmd += ["-fflags", "+genpts", "-avoid_negative_ts", "make_zero", str(tmp)]
    lost = 0
    with tempfile.TemporaryFile() as err:
        proc = subprocess.Popen(cmd, stderr=err, stdout=subprocess.PIPE, stdin=(
            subprocess.PIPE if how == "convert" else subprocess.DEVNULL))
        total = sum(s.duration for s in segs)
        reader = threading.Thread(target=_read_progress, daemon=True,
                                  args=(proc.stdout, total, on_progress))
        reader.start()
        try:
            if proc.stdin:
                try:
                    lost = _feed_sound(proc.stdin, segs, sounds, rate, channels, ffmpeg, ffprobe)
                    proc.stdin.close()
                except BrokenPipeError:
                    pass  # ffmpeg gave up; its own message says why
            code = proc.wait()
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()
            reader.join(5)
            proc.stdout.close()
        err.seek(0)
        text = err.read().decode(errors="replace")
    if code != 0 or not tmp.exists() or tmp.stat().st_size == 0:
        tmp.unlink(missing_ok=True)
        raise RuntimeError(f"ffmpeg failed ({code}): {text[-2000:]}")
    return lost


def merge(segs: list[PlannedSegment], output: Path, ffmpeg: str = "ffmpeg",
          ffprobe: str = "ffprobe", notes: list[str] | None = None, on_progress=None) -> Path:
    """Join segments without re-encoding the video.

    Sound never stops a backup: what can't be converted is left out, and `notes` says so.
    """
    notes = [] if notes is None else notes
    output.parent.mkdir(parents=True, exist_ok=True)
    check_free_space(output.parent, segs)
    list_path = output.with_suffix(".txt")
    tmp = output.with_suffix(".partial" + output.suffix)
    write_concat_list(segs, list_path)
    sounds = [probe_sound(Path(s.path), ffprobe) for s in segs]
    if not any(sounds):
        ways = ["drop"]
    elif len(set(sounds)) == 1 and sounds[0].codec in COPY_AUDIO:
        ways = ["copy", "convert", "drop"]
    else:
        ways = ["convert", "drop"]
    log.info("merging %d segments -> %s (sound: %s)", len(segs), output, ways[0])
    try:
        for i, how in enumerate(ways):
            try:
                lost = _join(segs, list_path, tmp, ffmpeg, ffprobe, sounds, how, on_progress)
            except RuntimeError as err:
                if i + 1 == len(ways) or "No space left" in str(err):
                    raise
                log.warning("joining %s with sound (%s) failed: %s", output.name, how, err)
                continue
            if lost == sum(1 for s in sounds if s) and lost:
                continue  # nothing but silence: better no sound track at all
            if how == "drop" and any(sounds):
                notes.append("saved without sound: it couldn't be converted")
            elif lost:
                notes.append(f"no sound in {lost} of {len(segs)} files: it couldn't be read")
            break
    finally:
        list_path.unlink(missing_ok=True)
    tmp.replace(output)
    return output


def validate_segments(segs: list[PlannedSegment], ffprobe: str = "ffprobe") -> tuple[
        list[PlannedSegment], list[str]]:
    """Split segments into (playable, rejected-paths) using ffprobe."""
    good, bad = [], []
    for s in segs:
        if probe_duration(Path(s.path), ffprobe) is None:
            bad.append(s.path)
        else:
            good.append(s)
    return good, bad
