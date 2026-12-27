"""Coeus's own recordings: uploaded without a local copy, and deleted by the rule. Above all,
nothing is deleted that YouTube doesn't have, and nothing in the mounted folder ever."""
import os
import shutil
import time
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import select

from coeus import settings_store as ss
from coeus.jobs import archive, keep
from coeus.models import ArchiveJob, Camera, YouTubeAccount
from coeus.recorder import NO_ROOM, RecordConfig, Recorder
from coeus.youtube import uploader as yt
from tests.conftest import HAS_FFMPEG

pytestmark = pytest.mark.skipif(not HAS_FFMPEG, reason="ffmpeg not installed")
TZ = ZoneInfo("Asia/Dubai")


@pytest.fixture(scope="module")
def footage(tmp_path_factory):
    import subprocess
    path = tmp_path_factory.mktemp("clip") / "clip.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc=s=160x120:r=10:d=1",
                    "-c:v", "libx264", "-preset", "ultrafast", str(path)], check=True)
    return path


@pytest.fixture
def porch(db, settings, footage):
    """A camera without a local copy, and a way to add its clips."""
    acct = YouTubeAccount(name="Home", client_config={"installed": {"client_id": "a"}},
                          credentials={"t": 1})
    db.add(acct)
    db.flush()
    cam = Camera(name="Porch", recording_folder="Porch", source="coeus", upload_only=True,
                 archive_enabled=True, yt_account_id=acct.id, rtsp_url="rtsp://x")
    db.add(cam)
    db.commit()
    folder = settings.own_recordings_dir / "Porch"
    folder.mkdir(parents=True)

    def clip(at: datetime, junk=False):
        epoch = int(at.replace(tzinfo=TZ).timestamp())
        p = folder / f"Porch-{at:%Y%m%d-%H%M%S}-{epoch}-1.mp4"
        p.write_bytes(b"junk") if junk else shutil.copy(footage, p)
        os.utime(p, (epoch + 1, epoch + 1))
        return p
    return SimpleNamespace(cam=cam, acct=acct, folder=folder, clip=clip)


class Tube:
    """YouTube: `state` is what becomes of every video uploaded from now on."""
    def __init__(self, monkeypatch, state=("processed", "")):
        self.state, self.videos, self.titles = state, {}, []
        monkeypatch.setattr(yt, "build_service", lambda creds, cb=None: self)
        monkeypatch.setattr(yt, "upload_video", self.upload)
        monkeypatch.setattr(yt, "video_visibility", lambda s, vid: "private")
        monkeypatch.setattr(yt, "upload_states", lambda s, ids: {
            v: self.videos.get(v, ("gone", "")) for v in ids})
        monkeypatch.setattr(archive, "add_to_camera_playlist", lambda *a: "PL")

    def upload(self, service, path, title, *a, **kw):
        assert path.stat().st_size > 0
        kw["on_progress"](0.5)
        vid = f"v{len(self.titles) + 1}"
        self.titles.append(title)
        self.videos[vid] = self.state
        return vid


def jobs(db):
    db.expire_all()
    return list(db.scalars(select(ArchiveJob).order_by(ArchiveJob.day, ArchiveJob.part)))


DAY = datetime(2025, 5, 16)
NIGHT = datetime(2025, 5, 17, 1, tzinfo=TZ)


def later(hours=2):
    return datetime.now(timezone.utc) + timedelta(hours=hours)


def full_round(settings, now=NIGHT):
    n = keep.plan_new_clips(settings, now)
    archive.run_worker(settings)
    return n


def test_parts_follow_the_clock_and_wait_until_they_are_over(porch, db, settings):
    for h, m in ((0, 0), (0, 10), (2, 50), (3, 0), (4, 0), (23, 50)):
        porch.clip(DAY + timedelta(hours=h, minutes=m))
    assert keep.plan_new_clips(settings, datetime(2025, 5, 16, 3, 5, tzinfo=TZ)) == 0
    assert keep.plan_new_clips(settings, datetime(2025, 5, 16, 3, 20, tzinfo=TZ)) == 1
    assert keep.plan_new_clips(settings, datetime(2025, 5, 16, 3, 30, tzinfo=TZ)) == 0  # once
    assert keep.plan_new_clips(settings, NIGHT) == 2
    assert [(j.part, j.parts, len(j.segments)) for j in jobs(db)] == [(1, 8, 3), (2, 8, 2), (8, 8, 1)]


def test_a_late_clip_gets_a_part_of_its_own(porch, db, settings):
    porch.clip(DAY)
    keep.plan_new_clips(settings, NIGHT)
    porch.clip(DAY + timedelta(minutes=10))
    assert keep.plan_new_clips(settings, NIGHT) == 1
    assert [j.part for j in jobs(db)] == [1, 9]


def test_files_go_only_after_youtube_has_finished(porch, db, settings, monkeypatch):
    tube = Tube(monkeypatch, ("processing", ""))
    a, b = porch.clip(DAY), porch.clip(DAY + timedelta(hours=3))
    assert full_round(settings) == 2
    assert [j.status for j in jobs(db)] == ["done", "done"] and len(set(tube.titles)) == 2
    keep.confirm_uploads(settings)
    assert keep.delete_uploaded(settings) == 0 and a.exists() and b.exists()
    tube.videos["v1"] = ("processed", "")
    keep.confirm_uploads(settings)
    assert keep.delete_uploaded(settings) == 1 and not a.exists() and b.exists()
    assert [(j.confirmed, j.cleaned) for j in jobs(db)] == [("yes", True), ("", False)]
    assert keep.delete_uploaded(settings) == 0 and keep.plan_new_clips(settings, NIGHT) == 0


def test_upload_fails(porch, db, settings, monkeypatch):
    Tube(monkeypatch)
    monkeypatch.setattr(yt, "upload_video", lambda *a, **k: (_ for _ in ()).throw(OSError("cut")))
    clip = porch.clip(DAY)
    full_round(settings)
    keep.confirm_uploads(settings)
    keep.delete_uploaded(settings)
    assert clip.exists() and jobs(db)[0].status == "merged" and jobs(db)[0].failures == 1


def test_youtube_rejects_the_video(porch, db, settings, monkeypatch):
    tube, mails = Tube(monkeypatch, ("rejected", "duplicate")), []
    monkeypatch.setattr(keep.notify, "problem", lambda s, key, subject, body: mails.append(body))
    clip = porch.clip(DAY)
    full_round(settings)
    keep.confirm_uploads(settings)
    keep.delete_uploaded(settings)
    job, = jobs(db)
    assert clip.exists() and job.status == "failed" and "copy of another video" in job.error
    assert len(mails) == 1 and "Nothing was deleted" in mails[0]
    archive.run_worker(settings)                # waits for the owner; not tried by itself
    assert len(tube.titles) == 1


def test_youtube_cannot_use_the_video(porch, db, settings, monkeypatch):
    """Tried again by itself, up to the chosen number of tries."""
    tube, mails = Tube(monkeypatch, ("failed", "conversion")), []
    monkeypatch.setattr(keep.notify, "problem", lambda s, key, subject, body: mails.append(body))
    ss.set_(db, "archive.max_tries", 2)
    db.commit()
    clip = porch.clip(DAY)
    full_round(settings)
    keep.confirm_uploads(settings)
    job, = jobs(db)
    assert (job.status, job.video_id, mails) == ("pending", "", []) and job.next_try_at
    job.next_try_at = None
    db.commit()
    archive.run_worker(settings)
    keep.confirm_uploads(settings)
    assert jobs(db)[0].status == "failed" and len(tube.titles) == 2 and len(mails) == 1
    assert clip.exists() and keep.delete_uploaded(settings) == 0


def test_a_video_that_vanished_before_it_was_confirmed(porch, db, settings, monkeypatch):
    tube = Tube(monkeypatch)
    clip = porch.clip(DAY)
    full_round(settings)
    tube.videos.clear()
    keep.confirm_uploads(settings)              # just uploaded: may not be listed yet
    assert jobs(db)[0].status == "done"
    keep.confirm_uploads(settings, later())
    assert jobs(db)[0].status == "failed" and clip.exists()


def test_youtube_does_not_answer(porch, db, settings, monkeypatch):
    Tube(monkeypatch)
    monkeypatch.setattr(yt, "upload_states", lambda *a: (_ for _ in ()).throw(OSError("offline")))
    clip = porch.clip(DAY)
    full_round(settings)
    keep.confirm_uploads(settings)
    assert keep.delete_uploaded(settings) == 0 and clip.exists()


def test_restart_between_confirming_and_deleting(porch, db, settings, monkeypatch):
    Tube(monkeypatch)
    a, b = porch.clip(DAY), porch.clip(DAY + timedelta(minutes=10))
    full_round(settings)
    keep.confirm_uploads(settings)
    a.unlink()                                  # the first file was gone when the power went
    archive.recover_interrupted()
    assert keep.delete_uploaded(settings) == 1 and not b.exists() and jobs(db)[0].cleaned


def test_restart_during_the_upload_keeps_everything(porch, db, settings, monkeypatch):
    Tube(monkeypatch)
    clip = porch.clip(DAY)
    keep.plan_new_clips(settings, NIGHT)
    archive.merge_job(settings, jobs(db)[0].id)
    archive._set(jobs(db)[0].id, status="uploading", upload_session_uri="uri")
    archive.recover_interrupted()
    assert keep.delete_uploaded(settings) == 0 and clip.exists()
    archive.run_worker(settings)
    assert jobs(db)[0].status == "done"


def test_unreadable_clip_is_left_out_but_not_deleted(porch, db, settings, monkeypatch):
    Tube(monkeypatch)
    good, bad = porch.clip(DAY), porch.clip(DAY + timedelta(minutes=10), junk=True)
    full_round(settings)
    keep.confirm_uploads(settings)
    keep.delete_uploaded(settings)
    assert not good.exists() and bad.exists() and jobs(db)[0].skipped == [str(bad)]
    assert keep.plan_new_clips(settings, NIGHT) == 0  # and isn't queued again and again


def test_never_deletes_outside_its_own_recordings(porch, db, settings, recordings):
    from tests.conftest import make_segment
    nas = make_segment(recordings, "Front Door", datetime(2025, 5, 16, 1))
    other = settings.own_recordings_dir / "Hall" / nas.name
    other.parent.mkdir()
    other.write_bytes(b"x")
    link = porch.folder / nas.name
    link.symlink_to(nas)
    sneaky = str(porch.folder / ".." / "Hall" / other.name)
    db.add(ArchiveJob(camera_folder="Porch", day="2025-05-16", part=1, status="done",
                      video_id="v", confirmed="yes", segments=[
                          {"path": p, "start": "2025-05-16T01:00:00", "duration": 1}
                          for p in (str(nas), str(link), sneaky, str(settings.data_dir / "coeus.db"))]))
    db.commit()
    assert keep.delete_uploaded(settings) == 0
    assert nas.exists() and other.exists() and (settings.data_dir / "coeus.db").exists()
    for folder in ("", ".", ".."):
        assert not keep._delete_own(settings, folder, other)
    assert other.exists()
    settings.recordings_dir = settings.own_recordings_dir  # a mount in the wrong place
    mine = porch.clip(DAY)
    assert not keep._delete_own(settings, "Porch", mine) and mine.exists()


@pytest.mark.parametrize("rule, gone", [("uploaded", {1, 5}), ("age", {1, 2, 3, 4, 5}), ("never", set())])
def test_the_rule_for_old_recordings(porch, db, settings, rule, gone):
    porch.cam.upload_only = False
    ss.set_(db, "recorder.delete_rule", rule)
    now = datetime(2025, 5, 20, 12, tzinfo=TZ).timestamp()
    files = {d: porch.clip(datetime(2025, 5, d, 9)) for d in (1, 2, 3, 4, 5, 19)}
    for d, status, confirmed in ((1, "done", "yes"), (2, "done", ""), (3, "failed", ""),
                                 (5, "cancelled", "")):  # 4 was never queued
        db.add(ArchiveJob(camera_folder="Porch", day=f"2025-05-0{d}", status=status,
                          confirmed=confirmed, segments=[
                              {"path": str(files[d]), "start": "", "duration": 1}]))
    db.commit()
    assert keep.clean_own_recordings(settings, now) == len(gone)
    assert {d for d, f in files.items() if not f.exists()} == gone


def test_cameras_without_backup_go_by_age(porch, db, settings):
    porch.cam.upload_only = porch.cam.archive_enabled = False
    db.commit()
    old, new = porch.clip(datetime(2025, 5, 1)), porch.clip(datetime(2025, 5, 19))
    assert keep.clean_own_recordings(settings, datetime(2025, 5, 20, tzinfo=TZ).timestamp()) == 1
    assert not old.exists() and new.exists()


def test_switching_back_leaves_no_hour_behind(porch, db, settings, monkeypatch):
    """Half a day went up in parts; the rest is queued once the day is over."""
    porch.clip(DAY)
    keep.plan_new_clips(settings, datetime(2025, 5, 16, 4, tzinfo=TZ))
    porch.cam.upload_only = False
    db.commit()
    porch.clip(DAY + timedelta(hours=20))
    assert keep.plan_new_clips(settings, datetime(2025, 5, 16, 21, tzinfo=TZ)) == 0
    assert keep.plan_new_clips(settings, NIGHT) == 1


def test_more_cameras_make_longer_videos(porch, db, settings):
    assert keep.upload_hours(db, porch.acct) == 3
    for n in range(14):
        db.add(Camera(name=f"C{n}", recording_folder=f"C{n}", source="coeus", upload_only=True,
                      archive_enabled=True, yt_account_id=porch.acct.id))
    db.flush()
    assert keep.upload_hours(db, porch.acct) == 4       # 15 cameras x 6 = 90 a day
    porch.acct.daily_upload_limit = 40
    assert keep.upload_hours(db, porch.acct) == 12


def test_owner_hears_before_and_when_the_room_is_full(porch, db, settings, monkeypatch):
    mails = []
    monkeypatch.setattr(keep.notify, "problem", lambda s, key, subject, body: mails.append(key))
    now = datetime.now(TZ).replace(tzinfo=None)
    clip = porch.clip(now - timedelta(hours=1))
    monkeypatch.setattr(keep.shutil, "disk_usage", lambda p: SimpleNamespace(free=10 ** 12))
    size = clip.stat().st_size
    for limit, expected in ((size * 10, []), (size * 1.2, ["behind"]), (size, ["behind:full"])):
        mails.clear()
        monkeypatch.setattr(keep, "limit_bytes", lambda db, n=int(limit): n)
        keep.check_space(settings)
        assert mails == expected
    clip.unlink()
    porch.clip(now - timedelta(days=3))
    monkeypatch.setattr(keep, "limit_bytes", lambda db: size * 100)
    mails.clear()
    keep.check_space(settings)
    assert mails == ["behind"]                          # plenty of room, but days late


def test_recorder_waits_for_room_and_deletes_nothing(porch, settings, monkeypatch):
    monkeypatch.setattr("coeus.recorder.LOOK_EVERY", 0.05)
    clip = porch.clip(DAY)
    rec = Recorder(RecordConfig(1, "Porch", "/no/such/camera", ("Porch",), 1), settings)
    rec.start()
    time.sleep(0.4)
    assert rec.error == NO_ROOM and rec._proc is None and clip.exists()
    rec.stop()
    rec.join(5)
    assert not rec.is_alive()


def test_recorder_stops_when_the_room_fills_up(porch, settings, monkeypatch, tmp_path):
    from tests.test_wall import camera_file
    monkeypatch.setattr("coeus.recorder.LOOK_EVERY", 0.2)
    camera = tmp_path / "camera"  # plays for ever at its own speed
    camera.write_text('#!/bin/sh\nexec ffmpeg -re -stream_loop -1 "$@"\n')
    camera.chmod(0o755)
    settings.ffmpeg = str(camera)
    rec = Recorder(RecordConfig(1, "Porch", str(camera_file(tmp_path / "c.mov", 3)), ("Porch",),
                                1024 ** 3), settings)
    room = {"full": False}
    monkeypatch.setattr(rec, "full", lambda: room["full"])
    rec.start()
    deadline = time.time() + 10
    while time.time() < deadline and rec._proc is None:
        time.sleep(0.1)
    time.sleep(1)
    assert rec.error == "" and rec._proc.poll() is None
    room["full"] = True
    while time.time() < deadline and rec.error != NO_ROOM:
        time.sleep(0.1)
    assert rec.error == NO_ROOM and rec._proc.poll() is not None
    rec.stop()


def test_only_cameras_with_an_account_are_recorded_without_a_copy(porch, db, settings, monkeypatch):
    from coeus.services import Runtime
    runtime, seen = Runtime(settings), []
    monkeypatch.setattr(runtime.recorders, "sync", lambda configs: seen.append(configs))
    runtime.sync_monitors()
    assert seen[-1][0].max_bytes == 50 * 1024 ** 3 and seen[-1][0].shares == ("Porch",)
    porch.cam.yt_account_id = None
    db.commit()
    runtime.sync_monitors()
    assert seen[-1] == []


# --- Tries and progress ------------------------------------------------------------------

def test_tries_and_waits_follow_the_settings(porch, db, settings, monkeypatch):
    Tube(monkeypatch)
    mails = []
    monkeypatch.setattr(archive.notify, "problem", lambda s, key, subject, body: mails.append(body))
    monkeypatch.setattr(yt, "upload_video", lambda *a, **k: (_ for _ in ()).throw(OSError("cut")))
    for key, value in (("archive.max_tries", 2), ("archive.retry_minutes", 5),
                       ("archive.retry_longer", False), ("archive.after_tries", "stop")):
        ss.set_(db, key, value)
    db.commit()
    porch.clip(DAY)
    full_round(settings)
    job, = jobs(db)
    wait = job.next_try_at.replace(tzinfo=timezone.utc) - datetime.now(timezone.utc)
    assert job.failures == 1 and timedelta(minutes=4) < wait < timedelta(minutes=6) and not mails
    archive.upload_job(settings, job.id)
    assert jobs(db)[0].status == "failed" and len(mails) == 1 and "Try again" in mails[0]


def test_picture_size_of_older_uploads(porch, db, settings):
    for n, path in enumerate((str(porch.clip(DAY)), "/gone.mp4")):
        db.add(ArchiveJob(camera_folder="Porch", day="2025-05-16", part=n + 1, status="done",
                          segments=[{"path": path, "start": "", "duration": 1}]))
    db.commit()
    keep.measure_pictures(settings)
    assert [j.picture for j in jobs(db)] == ["160x120", "?"]


def test_waits_grow_by_default(db):
    assert [archive._wait_minutes(db, n) for n in range(1, 8)] == [10, 30, 60, 180, 360, 360, 360]


def test_progress_is_reported_for_both_steps(porch, db, settings, monkeypatch):
    Tube(monkeypatch)
    seen = []

    class Watched(dict):
        def __setitem__(self, k, v):
            seen.append((v["step"], v["pct"]))
            super().__setitem__(k, v)
    monkeypatch.setattr(archive, "PROGRESS", Watched())
    for n in range(4):
        porch.clip(DAY + timedelta(minutes=10 * n))
    full_round(settings)
    assert ("uploading", 50.0) in seen and archive.PROGRESS == {}
    assert jobs(db)[0].picture == "160x120"
    merging = [p for step, p in seen if step == "merging"]
    assert merging[0] == 0 and merging == sorted(merging) and merging[-1] > 80
