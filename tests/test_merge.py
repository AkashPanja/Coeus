import subprocess
from datetime import date, datetime, timedelta
from pathlib import Path

import pytest

from coeus.recordings import merge as mg
from coeus.recordings.synology import scan_segments
from tests.conftest import HAS_FFMPEG, make_segment


def _segs(recordings, starts):
    for t in starts:
        make_segment(recordings, "Front Door", t)
    return scan_segments(recordings, "Front Door", starts[0].date())


def test_plan_splits_at_max_length(recordings):
    base = datetime(2025, 5, 16, 0, 27, 34)
    segs = _segs(recordings, [base + timedelta(minutes=30 * i) for i in range(48)])
    parts = mg.plan_parts(segs, [1800.0] * 48, max_part_seconds=11.9 * 3600)
    assert [len(p.segments) for p in parts] == [16, 16, 16]
    assert all(p.duration <= 12 * 3600 for p in parts)


def test_plan_caps_at_youtube_limit(recordings):
    base = datetime(2025, 5, 16, 0, 0, 0)
    segs = _segs(recordings, [base + timedelta(minutes=30 * i) for i in range(30)])
    parts = mg.plan_parts(segs, [1800.0] * 30, max_part_seconds=48 * 3600)
    assert all(p.duration <= mg.YOUTUBE_MAX_SECONDS for p in parts)


def test_gaps_recorded_or_split(recordings):
    base = datetime(2025, 5, 16, 1, 0, 0)
    starts = [base, base + timedelta(minutes=30), base + timedelta(hours=3)]
    segs = _segs(recordings, starts)
    parts = mg.plan_parts(segs, [1800.0] * 3, 11 * 3600, gap_seconds=120)
    assert len(parts) == 1 and len(parts[0].gaps) == 1
    assert parts[0].gaps[0][1] == pytest.approx(2 * 3600)
    split = mg.plan_parts(segs, [1800.0] * 3, 11 * 3600, gap_seconds=120, split_on_gaps=True)
    assert [len(p.segments) for p in split] == [2, 1]


def test_duration_fallback_uses_next_start(recordings):
    base = datetime(2025, 5, 16, 1, 0, 0)
    segs = _segs(recordings, [base, base + timedelta(minutes=29)])
    assert mg.estimate_durations(segs, ffprobe=None) == [29 * 60, 1800.0]


def test_chapters_and_timestamps():
    segs = [mg.PlannedSegment("a", "2025-05-16T12:27:34", 1800),
            mg.PlannedSegment("b", "2025-05-16T12:57:34", 1800)]
    assert mg.chapters(segs) == [(0.0, "12:27:34"), (1800.0, "12:57:34")]
    assert mg.fmt_ts(0) == "00:00" and mg.fmt_ts(3725) == "1:02:05"


@pytest.mark.skipif(not HAS_FFMPEG, reason="ffmpeg not installed")
def test_real_lossless_merge(recordings, tmp_path):
    base = datetime(2025, 5, 16, 12, 27, 34)
    for i in range(3):
        make_segment(recordings, "Front Door", base + timedelta(seconds=2 * i), seconds=2)
    segs = scan_segments(recordings, "Front Door", date(2025, 5, 16))
    durs = mg.estimate_durations(segs)
    assert all(1.5 < d < 2.6 for d in durs)
    part = mg.plan_parts(segs, durs, 3600)[0]
    out = mg.merge(part.segments, tmp_path / "out" / "merged.mp4")
    total = mg.probe_duration(out)
    assert total == pytest.approx(sum(durs), abs=0.5)
    assert not (tmp_path / "out" / "merged.txt").exists()


@pytest.mark.skipif(not HAS_FFMPEG, reason="ffmpeg not installed")
def test_validate_skips_corrupt(recordings):
    good = make_segment(recordings, "Front Door", datetime(2025, 5, 16, 1, 0, 0), seconds=1)
    bad = make_segment(recordings, "Front Door", datetime(2025, 5, 16, 1, 30, 0))  # junk bytes
    segs = [mg.PlannedSegment(str(good), "2025-05-16T01:00:00", 1),
            mg.PlannedSegment(str(bad), "2025-05-16T01:30:00", 1)]
    ok, rejected = mg.validate_segments(segs)
    assert [s.path for s in ok] == [str(good)] and rejected == [str(bad)]


@pytest.mark.skipif(not HAS_FFMPEG, reason="ffmpeg not installed")
def test_merge_with_relative_paths(recordings, tmp_path, monkeypatch):
    make_segment(recordings, "Front Door", datetime(2025, 5, 16, 1, 0, 0), seconds=1)
    monkeypatch.chdir(recordings.parent)
    segs = scan_segments(Path("recordings"), "Front Door", date(2025, 5, 16))
    assert not segs[0].path.is_absolute()
    part = mg.plan_parts(segs, mg.estimate_durations(segs), 3600)[0]
    out = mg.merge(part.segments, Path("work/out.mp4"))  # list file lives elsewhere
    assert mg.probe_duration(out) == pytest.approx(1, abs=0.3)


def _clip(path: Path, sound: str | None, video: str = "libx264", seconds: float = 3,
          rate: int = 8000, tone: int = 440) -> Path:
    """A recording as Surveillance Station writes it. ffmpeg itself won't put G.711 into MP4,
    so the file is written as its close relative MOV, or as Matroska where that is needed."""
    cmd = ["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i",
           f"testsrc=size=160x120:rate=10:duration={seconds}"]
    if sound:
        cmd += ["-f", "lavfi", "-i", f"sine=frequency={tone}:sample_rate={rate}:duration={seconds}",
                "-c:a", sound, "-ac", "1", "-ar", str(rate)]
    cmd += ["-c:v", video, "-pix_fmt", "yuv420p", "-preset", "ultrafast"]
    if video == "libx265":
        cmd += ["-x265-params", "log-level=error"]
    kind = "matroska" if sound in ("g726", "pcm_s16le") else "mov"
    subprocess.run([*cmd, "-video_track_timescale", "10240", "-f", kind, str(path)]
                   if kind == "mov" else [*cmd, "-f", kind, str(path)], check=True)
    return path


def _join(tmp_path, clips, **kw):
    segs = [mg.PlannedSegment(str(c), f"2025-05-16T01:00:{3 * i:02d}", 3)
            for i, c in enumerate(clips)]
    notes = []
    out = mg.merge(segs, tmp_path / "out" / "day.mp4", notes=notes, **kw)
    return out, notes


def _pictures(path: Path) -> list[str]:
    """Checksums of the decoded pictures: equal only if nothing was re-encoded."""
    out = subprocess.run(["ffmpeg", "-v", "error", "-i", str(path), "-map", "0:v:0",
                          "-f", "framemd5", "-"], capture_output=True, text=True,
                         check=True).stdout
    return [line.split(",")[-1].strip() for line in out.splitlines() if not line.startswith("#")]


def _loudness(path: Path, start: float, seconds: float) -> float:
    """Average level in dB (-91: silent)."""
    out = subprocess.run(["ffmpeg", "-hide_banner", "-ss", str(start), "-t", str(seconds), "-i",
                          str(path), "-map", "0:a:0", "-af", "volumedetect", "-f", "null", "-"],
                         capture_output=True, text=True, check=True).stderr
    return float(out.split("mean_volume:")[1].split()[0])


needs_ffmpeg = pytest.mark.skipif(not HAS_FFMPEG, reason="ffmpeg not installed")


@needs_ffmpeg
@pytest.mark.parametrize("video", ["libx264", "libx265"])
@pytest.mark.parametrize("sound", ["pcm_alaw", "pcm_mulaw"])
def test_camera_sound_that_mp4_cannot_hold(tmp_path, video, sound):
    clips = [_clip(tmp_path / f"{i}.mp4", sound, video) for i in range(3)]
    out, notes = _join(tmp_path, clips)
    assert notes == []
    assert mg.probe_sound(out).codec == "aac"
    assert mg.probe_duration(out) == pytest.approx(9, abs=0.2)
    assert _pictures(out) == [p for c in clips for p in _pictures(c)]  # copied, not re-encoded
    assert all(_loudness(out, t, 1) > -40 for t in (1, 4, 7))


@needs_ffmpeg
@pytest.mark.parametrize("sound", ["pcm_s16le", "g726"])
def test_other_uncompressed_sound(tmp_path, sound):
    out, notes = _join(tmp_path, [_clip(tmp_path / f"{i}.mp4", sound) for i in range(2)])
    assert notes == [] and mg.probe_sound(out).codec == "aac"
    assert _loudness(out, 1, 1) > -40 and _loudness(out, 4, 1) > -40


@needs_ffmpeg
def test_no_sound_at_all(tmp_path):
    out, notes = _join(tmp_path, [_clip(tmp_path / f"{i}.mp4", None) for i in range(2)])
    assert notes == [] and mg.probe_sound(out) is None
    assert mg.probe_duration(out) == pytest.approx(6, abs=0.2)


@needs_ffmpeg
@pytest.mark.parametrize("order", [("pcm_alaw", None, "aac", "pcm_alaw"),
                                   (None, "pcm_alaw", None, "pcm_mulaw")])
def test_sound_comes_and_goes_during_the_day(tmp_path, order):
    clips = [_clip(tmp_path / f"{i}.mp4", s, rate=16000 if s == "aac" else 8000)
             for i, s in enumerate(order)]
    assert len({mg.probe_format(c) for c in clips}) == 1  # stays one video on YouTube
    out, notes = _join(tmp_path, clips)
    assert notes == [] and mg.probe_duration(out) == pytest.approx(12, abs=0.2)
    for i, s in enumerate(order):  # the sound stays with its own picture
        level = _loudness(out, 3 * i + 0.5, 2)
        assert level > -40 if s else level < -70, (i, s, level)


@needs_ffmpeg
def test_matching_aac_is_copied(tmp_path, monkeypatch):
    clips = [_clip(tmp_path / f"{i}.mp4", "aac") for i in range(2)]
    monkeypatch.setattr(mg, "_feed_sound", None)  # would fail if anything were converted
    out, notes = _join(tmp_path, clips)
    assert notes == [] and mg.probe_sound(out).codec == "aac"


@needs_ffmpeg
def test_sound_that_cannot_be_converted_is_left_out(tmp_path):
    """The backup matters more than its sound."""
    clips = [_clip(tmp_path / f"{i}.mp4", "pcm_alaw") for i in range(2)]
    fake = tmp_path / "ffmpeg"
    fake.write_text('#!/bin/sh\nfor a; do case "$a" in s16le) echo broken >&2; exit 1;; esac; '
                    'done\nexec ffmpeg "$@"\n')
    fake.chmod(0o755)
    out, notes = _join(tmp_path, clips, ffmpeg=str(fake))
    assert mg.probe_sound(out) is None and "without sound" in notes[0]
    assert _pictures(out) == [p for c in clips for p in _pictures(c)]
    assert sorted(p.name for p in out.parent.iterdir()) == ["day.mp4"]


@needs_ffmpeg
def test_unreadable_sound_in_one_file(tmp_path, monkeypatch):
    clips = [_clip(tmp_path / f"{i}.mp4", "pcm_alaw") for i in range(2)]
    clips.append(_clip(tmp_path / "2.mp4", None))
    real = mg.probe_sound
    monkeypatch.setattr(mg, "probe_sound", lambda p, f="ffprobe": (
        mg.Sound("unknown", 8000, 1) if Path(p).name == "2.mp4" else real(p, f)))
    out, notes = _join(tmp_path, clips)
    assert notes == ["no sound in 1 of 3 files: it couldn't be read"]
    assert _loudness(out, 1, 1) > -40 and _loudness(out, 7, 1) < -70


@needs_ffmpeg
def test_a_real_failure_is_still_reported(tmp_path):
    clip = _clip(tmp_path / "0.mp4", "pcm_alaw")
    with pytest.raises(RuntimeError, match="ffmpeg failed"):
        _join(tmp_path, [clip], ffmpeg="false")
    assert list((tmp_path / "out").iterdir()) == []
