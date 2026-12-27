import os
from datetime import date, datetime, timedelta

import pytest
from sqlalchemy import select

from coeus import settings_store as ss
from coeus.jobs import archive
from coeus.models import ArchiveJob, Camera, YouTubeAccount
from coeus.youtube import uploader as yt
from tests.conftest import HAS_FFMPEG, make_segment

pytestmark = pytest.mark.skipif(not HAS_FFMPEG, reason="ffmpeg not installed")
DAY = date(2025, 5, 16)


def client(cid):
    return {"installed": {"client_id": cid, "client_secret": "s"}}


@pytest.fixture
def planned(db, settings, recordings):
    base = datetime(2025, 5, 16, 12, 27, 34)
    for i in range(3):
        make_segment(recordings, "Front Door", base + timedelta(seconds=2 * i), seconds=2)
    acct = YouTubeAccount(name="Home", client_config=client("proj-a"), credentials={"t": 1})
    db.add(acct)
    db.flush()
    db.add(Camera(name="Front Door", recording_folder="Front Door", archive_enabled=True,
                  yt_title_template="{camera} {date} {start}-{end}", yt_privacy="private",
                  yt_account_id=acct.id))
    ss.set_(db, "archive.max_part_hours", 0.0013)  # 4.7 s parts -> 2 + 1 segments
    jobs = archive.plan_day(db, settings, "Front Door", DAY)
    db.commit()
    return jobs


def test_plan_is_idempotent(planned, db, settings):
    assert [j.part for j in planned] == [1, 2] and planned[0].parts == 2
    again = archive.plan_day(db, settings, "Front Door", DAY)
    assert sorted(j.id for j in again) == sorted(j.id for j in planned)


def test_worker_merges_uploads_and_cleans(planned, db, settings, monkeypatch):
    uploads = []
    monkeypatch.setattr(yt, "build_service", lambda creds, cb=None: object())

    def fake_upload(service, path, title, desc, privacy, category, resume_uri, on_session=None,
                    on_progress=None):
        assert path.exists() and path.stat().st_size > 0
        on_session("https://upload/session/1")
        uploads.append((title, privacy))
        return f"vid{len(uploads)}"

    monkeypatch.setattr(yt, "upload_video", fake_upload)
    archive.run_worker(settings)
    db.expire_all()
    jobs = db.scalars(select(ArchiveJob).order_by(ArchiveJob.part)).all()
    assert [j.status for j in jobs] == ["done", "done"]
    assert [j.video_id for j in jobs] == ["vid1", "vid2"]
    assert uploads[0] == ("Front Door 2025-05-16 12:27-12:27", "private")
    assert not any(settings.work_dir.rglob("*.mp4"))  # deleted after upload
    assert archive.quota_state(db, db.get(YouTubeAccount, 1))[1] == 2


def test_quota_exceeded_pauses_uploads(planned, db, settings, monkeypatch):
    monkeypatch.setattr(yt, "build_service", lambda creds, cb=None: object())

    def boom(*a, **k):
        raise yt.QuotaExceeded("quotaExceeded")

    monkeypatch.setattr(yt, "upload_video", boom)
    archive.run_worker(settings)
    db.expire_all()
    statuses = [j.status for j in db.scalars(select(ArchiveJob).order_by(ArchiveJob.part))]
    assert statuses == ["merged", "pending"]  # stops merging too, so disk doesn't fill
    assert archive.quota_state(db, db.get(YouTubeAccount, 1))[0] is True


def test_recover_interrupted(planned, db):
    planned[0].status, planned[1].status = "merging", "uploading"
    db.commit()
    archive.recover_interrupted()
    db.expire_all()
    assert [j.status for j in db.scalars(select(ArchiveJob).order_by(ArchiveJob.part))] == [
        "pending", "merged"]


def test_joins_that_failed_on_camera_sound_start_again_after_the_update(planned, db):
    old = ("try 3 failed: joining the files failed: ffmpeg failed (234): [mp4 @ 0x5] Could not find "
           "tag for codec pcm_alaw in stream #1, codec not currently supported in container")
    later = datetime(2099, 1, 1)
    planned[0].status, planned[0].error, planned[0].failures = "failed", old, 3
    planned[1].status, planned[1].error, planned[1].failures = "failed", "disk is full", 3
    planned[0].next_try_at = later
    db.commit()
    archive.recover_interrupted()
    db.expire_all()
    first, second = db.scalars(select(ArchiveJob).order_by(ArchiveJob.part))
    assert (first.status, first.error, first.failures, first.next_try_at) == ("pending", "", 0, None)
    assert (second.status, second.error) == ("failed", "disk is full")


def test_exhausted_account_does_not_block_others(planned, db, settings, recordings,
                                                 monkeypatch):
    # Second camera on another Google project, plus a third account sharing project A.
    make_segment(recordings, "Street", datetime(2025, 5, 16, 9, 0, 0), seconds=1)
    b = YouTubeAccount(name="Office", client_config=client("proj-b"), credentials={"t": 2})
    shared = YouTubeAccount(name="Home 2", client_config=client("proj-a"), credentials={"t": 3})
    db.add_all([b, shared])
    db.flush()
    db.add(Camera(name="Street", recording_folder="Street", archive_enabled=True,
                  yt_account_id=b.id))
    archive.plan_day(db, settings, "Street", DAY)
    archive._update_quota(db, "proj-a", block=True)
    db.commit()
    monkeypatch.setattr(yt, "build_service", lambda creds, cb=None: creds)
    used = []
    monkeypatch.setattr(yt, "upload_video",
                        lambda service, *a, **k: used.append(service["t"]) or "v")
    archive.run_worker(settings)
    db.expire_all()
    by_cam = {j.camera_folder: j.status for j in db.scalars(select(ArchiveJob))}
    assert by_cam["Street"] == "done" and used == [2]
    gate = db.scalars(select(ArchiveJob).where(ArchiveJob.camera_folder == "Front Door")).all()
    assert {j.status for j in gate} == {"pending"}  # not even merged while quota is out
    assert "quota" in gate[0].error
    assert archive.quota_state(db, db.get(YouTubeAccount, shared.id))[0] is True  # same project


def test_camera_without_account_is_skipped(planned, db, settings):
    cam = db.scalar(select(Camera))
    cam.yt_account_id = None
    db.commit()
    archive.run_worker(settings)
    db.expire_all()
    jobs = db.scalars(select(ArchiveJob)).all()
    assert {j.status for j in jobs} == {"pending"}
    assert "no YouTube account" in jobs[0].error


class FakeYT:
    """Stands in for the YouTube API client in playlist tests."""
    def __init__(self):
        self.playlists, self.items = [], []


def test_each_camera_gets_its_own_private_playlist(planned, db, settings, monkeypatch):
    api = FakeYT()
    monkeypatch.setattr(yt, "build_service", lambda creds, cb=None: api)
    privacy = []
    monkeypatch.setattr(yt, "upload_video", lambda service, path, title, desc, priv, *a, **k:
                        privacy.append(priv) or f"v{len(privacy)}")
    monkeypatch.setattr(yt, "create_playlist", lambda service, title, desc="":
                        api.playlists.append(title) or f"PL{len(api.playlists)}")
    monkeypatch.setattr(yt, "add_to_playlist", lambda service, pl, vid: api.items.append((pl, vid)))
    cam = db.scalar(select(Camera))
    db.commit()
    archive.run_worker(settings)
    db.expire_all()
    cam = db.scalar(select(Camera))
    assert privacy == ["private", "private"]
    assert api.playlists == ["Front Door — Coeus archive"]  # created once, then reused
    assert api.items == [("PL1", "v1"), ("PL1", "v2")]
    assert cam.yt_playlist_id == "PL1" and cam.yt_playlist_account_id == cam.yt_account_id


def test_playlist_quota_error_does_not_reupload(planned, db, settings, monkeypatch):
    monkeypatch.setattr(yt, "build_service", lambda creds, cb=None: object())
    uploads = []
    monkeypatch.setattr(yt, "upload_video", lambda *a, **k: uploads.append(1) or "v1")

    def no_quota(*a, **k):
        raise yt.QuotaExceeded("quota")

    monkeypatch.setattr(yt, "create_playlist", no_quota)
    archive.run_worker(settings)
    db.expire_all()
    jobs = db.scalars(select(ArchiveJob).order_by(ArchiveJob.part)).all()
    assert uploads == [1] and jobs[0].status == "done" and "playlist" in jobs[0].error
    assert jobs[1].status == "pending"  # quota is out: stop for today


# --- Footage that used to get lost or mistimed ---------------------------------------------

def one_camera(db, folder="C", **kw):
    a = YouTubeAccount(name="H", client_config=client("p"), credentials={"t": 1})
    db.add(a)
    db.flush()
    db.add(Camera(name=folder, recording_folder=folder, archive_enabled=True,
                  yt_account_id=a.id, **kw))
    db.commit()
    return a


def jobs_of(db):
    db.expire_all()
    return db.scalars(select(ArchiveJob).order_by(ArchiveJob.day, ArchiveJob.part)).all()


def test_unreadable_file_does_not_shift_the_times(db, settings, recordings, monkeypatch):
    base = datetime(2025, 5, 16, 12, 0, 0)
    for i in range(4):  # the second file is broken
        make_segment(recordings, "C", base + timedelta(seconds=20 * i), 0 if i == 1 else 12)
    one_camera(db)
    archive.plan_day(db, settings, "C", DAY)
    db.commit()
    monkeypatch.setattr(yt, "build_service", lambda c, cb=None: object())
    monkeypatch.setattr(archive, "add_to_camera_playlist", lambda *a: "PL")
    desc = []
    monkeypatch.setattr(yt, "upload_video",
                        lambda s, p, t, d, *a, **k: desc.append(d) or "v")
    archive.run_worker(settings)
    job = jobs_of(db)[0]
    assert [s["start"][11:] for s in job.segments] == ["12:00:00", "12:00:40", "12:01:00"]
    assert abs(job.duration_s - 36) < 0.5
    assert "00:24 12:01:00" in desc[0] and "12:00:20" not in desc[0]
    assert "skipped 1 unreadable" in job.error or job.status == "done"


def test_resolution_change_starts_a_new_part(db, settings, recordings):
    import subprocess
    base = datetime(2025, 5, 16, 12, 0, 0)
    make_segment(recordings, "C", base, 2)
    other = make_segment(recordings, "C", base + timedelta(seconds=2))
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i",
                    "testsrc=size=320x240:rate=15:duration=2", "-pix_fmt", "yuv420p",
                    str(other)], check=True)
    os.utime(other, (1, 1))  # finished long ago
    one_camera(db)
    assert [len(j.segments) for j in archive.plan_day(db, settings, "C", DAY)] == [1, 1]


def make_due(db):
    for j in jobs_of(db):
        j.next_try_at = None
    db.commit()


@pytest.fixture
def mails(monkeypatch):
    from coeus import notify
    sent = []
    monkeypatch.setattr(notify, "mail_config", lambda: {"host": "mail.test", "to": "me@test"})
    monkeypatch.setattr(notify, "send", lambda cfg, subject, body: sent.append((subject, body)))
    return sent


def test_three_failed_tries_then_one_email_and_still_queued(planned, db, settings, monkeypatch,
                                                            mails):
    from google.auth.exceptions import TransportError

    def offline(*a, **k):
        raise TransportError("no internet")
    monkeypatch.setattr(yt, "build_service", offline)
    for n in (1, 2, 3):
        archive.run_worker(settings)
        archive.run_worker(settings)  # not due yet: doesn't count as another try
        jobs = jobs_of(db)
        assert [j.status for j in jobs] == ["merged", "pending"]  # one file on disk, not two
        assert jobs[0].failures == n and len(mails) == (n == 3)
        make_due(db)
    subject, body = mails[0]
    assert "Front Door, 2025-05-16, part 1 of 2" in subject and "no internet" in body
    archive.run_worker(settings)  # a fourth failure the same day: no second mail
    assert len(mails) == 1
    make_due(db)
    monkeypatch.setattr(yt, "build_service", lambda c, cb=None: object())
    monkeypatch.setattr(archive, "add_to_camera_playlist", lambda *a: "PL")
    monkeypatch.setattr(yt, "upload_video", lambda *a, **k: "v")
    archive.run_worker(settings)
    assert [j.status for j in jobs_of(db)] == ["done", "done"]


def test_dead_youtube_sign_in_mails_and_waits_for_reconnect(planned, db, settings, monkeypatch,
                                                            mails):
    def rejected(*a, **k):
        raise yt.NotConnected("invalid_grant")
    monkeypatch.setattr(yt, "build_service", rejected)
    for _ in range(3):
        archive.run_worker(settings)
        make_due(db)
    assert len(mails) == 1 and "Reconnect it" in mails[0][1]
    acct = db.get(YouTubeAccount, 1)
    assert "signed “Home” out" in archive.account_unavailable(db, acct)
    acct.auth_error = ""
    archive.retry_waiting(db, acct)
    db.commit()
    assert jobs_of(db)[0].failures == 0


def test_quota_wait_is_not_a_failed_try(planned, db, settings, monkeypatch, mails):
    def full(*a, **k):
        raise yt.QuotaExceeded("quotaExceeded")
    monkeypatch.setattr(yt, "build_service", lambda c, cb=None: object())
    monkeypatch.setattr(yt, "upload_video", full)
    for _ in range(4):
        archive.run_worker(settings)
    assert jobs_of(db)[0].failures == 0 and mails == []


def test_warns_before_the_nas_deletes_waiting_footage(db, settings, recordings, mails):
    from zoneinfo import ZoneInfo
    for d in range(10, 17):
        make_segment(recordings, "C", datetime(2025, 5, d, 9, 0, 0))
    one_camera(db)
    db.add_all([ArchiveJob(camera_folder="C", day="2025-05-10", status="merged"),
                ArchiveJob(camera_folder="C", day="2025-05-14", status="pending")])
    db.commit()
    now = datetime(2025, 5, 18, 9, 0, tzinfo=ZoneInfo(settings.timezone))
    archive.check_backup(settings, now)
    assert "2025-05-10" in mails[0][1] and "2025-05-14" not in mails[0][1]
    assert "C recorded nothing on 2025-05-17" in mails[1][0]
    archive.check_backup(settings, now)
    assert len(mails) == 2


def test_missing_merged_file_is_merged_again(planned, db, settings, monkeypatch):
    planned[0].status, planned[0].output_path = "merged", "/nowhere/x.mp4"
    db.commit()
    assert archive.upload_job(settings, planned[0].id) == "unavailable"
    assert jobs_of(db)[0].status == "pending"


def test_cancel_gives_the_disk_space_back(planned, db, settings):
    archive.merge_job(settings, planned[0].id)
    job = jobs_of(db)[0]
    assert any(settings.work_dir.rglob("*.mp4"))
    archive.cancel_job(db, job)
    assert not any(settings.work_dir.rglob("*.mp4")) and job.status == "cancelled"


def test_missed_days_are_caught_up(db, settings, recordings):
    from zoneinfo import ZoneInfo
    tz = ZoneInfo("Asia/Dubai")
    for d in (14, 15, 16, 17):
        make_segment(recordings, "C", datetime(2025, 5, d, 9, 0, 0))
    one_camera(db)
    days = lambda: sorted({j.day for j in jobs_of(db)})  # noqa: E731
    archive.plan_due(settings, datetime(2025, 5, 15, 1, 0, tzinfo=tz))   # before 01:30
    assert days() == []
    archive.plan_due(settings, datetime(2025, 5, 15, 2, 0, tzinfo=tz))
    assert days() == ["2025-05-14"]
    # Off for two nights, back on in the afternoon.
    archive.plan_due(settings, datetime(2025, 5, 17, 15, 0, tzinfo=tz))
    assert days() == ["2025-05-14", "2025-05-15", "2025-05-16"]


def test_unmounted_share_does_not_skip_the_day(db, settings, recordings):
    from zoneinfo import ZoneInfo
    now = datetime(2025, 5, 17, 2, 0, tzinfo=ZoneInfo("Asia/Dubai"))
    one_camera(db)
    archive.plan_due(settings, now)
    db.expire_all()
    assert ss.get(db, "archive.last_planned_day") == ""
    make_segment(recordings, "C", datetime(2025, 5, 16, 9, 0, 0))
    archive.plan_due(settings, now)
    assert len(jobs_of(db)) == 1


def test_daily_run_uses_the_configured_time_zone(settings, db):
    from coeus.jobs.scheduler import build_scheduler
    trigger = build_scheduler(settings).get_job("archive-daily").trigger
    assert str(trigger.timezone) == "Asia/Dubai"


# --- Who can watch the uploads ---------------------------------------------------------------

class Tube:
    """YouTube as Coeus sees it. `locks`: it keeps everything private whatever it is told."""
    def __init__(self, monkeypatch, locks=False):
        self.sent, self.now, self.resumed, self.locks = [], {}, [], locks
        self.during = lambda: None
        monkeypatch.setattr(yt, "build_service", lambda creds, cb=None: self)
        monkeypatch.setattr(yt, "upload_video", self.upload)
        monkeypatch.setattr(yt, "video_visibility", lambda s, vid: self.now[vid])
        monkeypatch.setattr(yt, "make_private", lambda s, vid: self.now.update({vid: "private"}))
        monkeypatch.setattr(archive, "add_to_camera_playlist", lambda *a: "PL")

    def upload(self, service, path, title, desc, privacy, category, resume_uri, **kw):
        self.sent.append(privacy)
        self.resumed.append(resume_uri)
        vid = f"v{len(self.sent)}"
        self.now[vid] = "private" if self.locks else privacy
        self.during()
        return vid


def _public(db, value=True):
    db.scalar(select(Camera)).yt_public = value
    db.commit()


def _done(db, settings):
    archive.run_worker(settings)
    db.expire_all()
    jobs = db.scalars(select(ArchiveJob).order_by(ArchiveJob.part)).all()
    assert {j.status for j in jobs} == {"done"}
    return jobs


def test_uploads_are_private_unless_the_camera_is_public(planned, db, settings, monkeypatch):
    tube = Tube(monkeypatch)
    db.scalar(select(Camera)).yt_privacy = "public"  # left by the first version: never read
    db.commit()
    jobs = _done(db, settings)
    assert tube.sent == ["private", "private"] and jobs[0].visibility == "private"
    assert jobs[0].error == ""


def test_public_camera_uploads_public_videos(planned, db, settings, monkeypatch):
    tube = Tube(monkeypatch)
    _public(db)
    jobs = _done(db, settings)
    assert tube.sent == ["public", "public"]
    assert [(j.visibility, j.error) for j in jobs] == [("public", "")] * 2


def test_says_so_when_youtube_keeps_a_video_private(planned, db, settings, monkeypatch):
    Tube(monkeypatch, locks=True)
    _public(db)
    jobs = _done(db, settings)
    assert jobs[0].visibility == "private" and "YouTube kept this video private" in jobs[0].error


def test_a_folder_shared_with_a_private_camera_stays_private(planned, db, settings, monkeypatch):
    _public(db)
    db.add(Camera(name="Same folder", recording_folder="Front Door"))
    db.commit()
    assert not archive.is_public(db, "Front Door")
    assert not archive.is_public(db, "No such folder")


def test_switched_to_private_during_the_upload(planned, db, settings, monkeypatch):
    from coeus.db import session_scope
    tube = Tube(monkeypatch)
    _public(db)

    def switch():
        with session_scope() as other:
            other.scalar(select(Camera)).yt_public = False
    tube.during = switch
    jobs = _done(db, settings)
    assert tube.sent == ["public", "private"] and set(tube.now.values()) == {"private"}
    assert [j.visibility for j in jobs] == ["private", "private"]


def test_owner_is_told_when_a_video_cannot_be_made_private(planned, db, settings, monkeypatch):
    tube = Tube(monkeypatch)
    _public(db)
    mails = []
    monkeypatch.setattr(archive.notify, "problem", lambda s, key, subject, body: mails.append(subject))

    def refuse(service, vid):
        raise RuntimeError("no")
    monkeypatch.setattr(yt, "make_private", refuse)
    tube.during = lambda: _public(db, False)
    jobs = _done(db, settings)
    assert jobs[0].visibility == "public" and "should be private" in jobs[0].error
    assert len(mails) == 1 and "may be public" in mails[0]


@pytest.mark.parametrize("was, public, resumed", [(True, False, ""), (False, True, ""),
                                                  (True, True, "uri"), (False, False, "uri")])
def test_a_half_done_upload_never_keeps_the_old_choice(planned, db, settings, monkeypatch, was,
                                                       public, resumed):
    tube = Tube(monkeypatch)
    out = settings.work_dir / "half.mp4"
    out.write_bytes(b"x")
    job = planned[0]
    job.status, job.output_path, job.upload_session_uri = "merged", str(out), "uri"
    job.asked_public = was
    _public(db, public)
    assert archive.upload_job(settings, job.id) == "done"
    assert tube.sent == ["public" if public else "private"] and tube.resumed == [resumed]
