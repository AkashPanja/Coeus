"""The wall: days, timeline, recorded files, live view, recorder and first run."""
import os
import subprocess
import time
from datetime import date, datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from coeus.db import session_scope
from coeus.live import LiveManager
from coeus.models import Camera, Event, User
from coeus.recorder import RecordConfig, Recorder, delete_old
from coeus.recordings.merge import probe_sound
from tests.conftest import HAS_FFMPEG, make_segment
from tests.test_users import add_user, sign_in
from tests.test_web import client, csrf, login  # noqa: F401  (client is a fixture)

needs_ffmpeg = pytest.mark.skipif(not HAS_FFMPEG, reason="needs ffmpeg")
DUBAI = timezone(timedelta(hours=4))


def cameras(client):  # noqa: F811
    login(client)
    with session_scope() as db:
        db.add_all([Camera(name="Front Door", recording_folder="Front Door", rotate=90),
                    Camera(name="Street", recording_folder="Street", rtsp_url="rtsp://x")])


def test_wall_page_knows_its_cameras(client):  # noqa: F811
    cameras(client)
    page = client.get("/").text
    assert '"name": "Street"' in page and '"rotate": 90' in page and "wall.js" in page


@needs_ffmpeg
def test_timeline_lists_what_is_recorded(client, recordings):  # noqa: F811
    cameras(client)
    at = datetime(2025, 5, 17, 23, 59, 30)
    make_segment(recordings, "Street", datetime(2025, 5, 17, 9, 0), seconds=3)
    make_segment(recordings, "Street", at, seconds=2)
    with session_scope() as db:
        db.add(Event(camera_id=2, camera_name="Street", type="motion",
                     ts=datetime(2025, 5, 17, 9, 0, 1, tzinfo=DUBAI).astimezone(timezone.utc)))
    assert client.get("/api/days").json()["days"] == ["2025-05-16", "2025-05-17"]
    client.get("/api/timeline?day=2025-05-17")
    for _ in range(40):  # real lengths are measured in the background
        d = client.get("/api/timeline?day=2025-05-17").json()
        lanes = {c["id"]: c["clips"] for c in d["cameras"]}
        if len(lanes[2]) == 2 and abs(lanes[2][0][2] - 3) < .3:
            break
        time.sleep(.1)
    first = datetime(2025, 5, 17, 9, 0, tzinfo=DUBAI).timestamp()
    assert lanes[1] == [] and lanes[2][0][1] == first and abs(lanes[2][0][2] - 3) < .3
    assert d["events"][0]["t"] == first + 1 and d["start"] == first - 9 * 3600
    r = client.get(f"/media/clips/{lanes[2][0][0]}", headers={"Range": "bytes=0-99"})
    assert r.status_code == 206 and len(r.content) == 100


@needs_ffmpeg
def test_viewers_only_get_their_cameras(client, recordings):  # noqa: F811
    cameras(client)
    at = datetime(2025, 5, 16, 15, 0)
    path = make_segment(recordings, "Front Door", at, seconds=2)
    end = at.replace(tzinfo=DUBAI).timestamp() + 2
    os.utime(path, (end, end))
    d = client.get("/api/timeline?day=2025-05-16").json()
    clip = d["cameras"][0]["clips"][0][0]
    add_user(client, "ravi", role="viewer", cameras="some", camera_ids="2")
    ravi = sign_in(client, "ravi")
    assert "Front Door" not in ravi.get("/").text
    assert [c["id"] for c in ravi.get("/api/timeline?day=2025-05-16").json()["cameras"]] == [2]
    assert ravi.get("/api/days").json()["days"] == []
    assert ravi.get(f"/media/clips/{clip}").status_code == 404
    assert ravi.get("/media/live/1/live.m3u8").status_code == 404
    assert client.get(f"/media/clips/{clip}").status_code == 200


def test_live_names_are_checked(client):  # noqa: F811
    cameras(client)
    for name in ("..%2Fsecret.key", "x.ts", "live.m3u8.bak"):
        assert client.get(f"/media/live/2/{name}").status_code == 404


def camera_file(path, seconds):
    """Drawn footage with the G.711 sound most cameras send."""
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i",
                    f"testsrc=s=160x120:r=10:d={seconds}", "-f", "lavfi", "-i",
                    f"sine=sample_rate=8000:duration={seconds}", "-c:v", "libx264", "-g", "10",
                    "-c:a", "pcm_alaw", "-f", "mov", str(path)], check=True)
    return path


@needs_ffmpeg
def test_live_view_starts_and_stops_with_the_viewer(tmp_path):
    src = camera_file(tmp_path / "cam.mp4", 6)
    camera = tmp_path / "ffmpeg-camera"  # plays the file for ever, at its own speed
    camera.write_text('#!/bin/sh\nexec ffmpeg -re -stream_loop -1 "$@"\n')
    camera.chmod(0o755)
    live = LiveManager(tmp_path / "live", str(camera))
    playlist = live.file(1, str(src), "live.m3u8")
    assert playlist and "#EXTM3U" in playlist.read_text()
    piece = [x for x in playlist.read_text().splitlines() if x.endswith(".ts")][0]
    assert live.file(1, str(src), piece).stat().st_size > 0
    assert probe_sound(live.file(1, str(src), piece)).codec == "aac"
    assert live.file(2, str(src), piece) is None  # a piece never starts a stream
    live.stop_all()
    assert not (tmp_path / "live" / "1").exists()


@needs_ffmpeg
def test_recorder_writes_files_the_timeline_reads(settings, tmp_path):
    from zoneinfo import ZoneInfo

    from coeus.recordings.synology import days_on_disk
    src = camera_file(tmp_path / "cam.mp4", 4)
    rec = Recorder(RecordConfig(1, "Porch", str(src)), settings)
    rec.start()
    deadline = time.time() + 15
    while time.time() < deadline and not list(settings.own_recordings_dir.rglob("*.mp4")):
        time.sleep(.2)
    rec.stop()
    files = list(settings.own_recordings_dir.rglob("*.mp4"))
    assert files and any((s := probe_sound(f)) and s.codec == "aac" for f in files)
    today = datetime.now(ZoneInfo(settings.timezone)).date()
    assert today in set(days_on_disk(settings.own_recordings_dir, "Porch"))


def test_old_own_recordings_go_unless_not_backed_up(settings, tmp_path):
    folder = tmp_path / "Porch"
    folder.mkdir()
    now = datetime(2025, 5, 20, 12, tzinfo=DUBAI)
    files = {}
    for day in (1, 2, 19):
        at = datetime(2025, 5, day, 9, 0)
        files[day] = folder / f"Porch-{at:%Y%m%d-%H%M%S}-{int(at.replace(tzinfo=DUBAI).timestamp())}-1.mp4"
        files[day].write_bytes(b"x")
    assert delete_old(folder, 7, lambda d: d != date(2025, 5, 2), now.timestamp()) == 1
    assert [f.exists() for f in files.values()] == [False, True, True]


# --- First run -----------------------------------------------------------------------

@pytest.fixture
def fresh(settings):
    settings.admin_password = ""
    from coeus.main import create_app
    with TestClient(create_app(settings)) as c:
        yield c


def first(c, name="asha", password="long-enough", repeat=None):
    return c.post("/setup", data={"csrf_token": csrf(c, "/setup"), "username": name,
                                  "password": password, "repeat": repeat or password})


def test_first_run_asks_only_for_a_login(fresh):
    assert fresh.get("/", follow_redirects=False).headers["location"] == "/setup"
    assert fresh.get("/login", follow_redirects=False).headers["location"] == "/setup"
    page = fresh.get("/setup").text
    assert "Create your login" in page and page.count("<input") == 4  # with the hidden token
    assert "at least 8" in first(fresh, password="short").text
    assert "match" in first(fresh, repeat="something-else").text
    r = first(fresh)
    assert "Add your first camera" in r.text and "Welcome, asha" in r.text
    for path in ("/automations", "/recordings", "/settings", "/events", "/cameras", "/system",
                 "/youtube", "/persons", "/users", "/automations/new", "/jobs"):
        assert fresh.get(path).status_code == 200, path  # makes sense with nothing set up
    with session_scope() as db:
        assert db.query(User).one().is_admin


def test_setup_closes_for_good(fresh):
    first(fresh)
    other = TestClient(fresh.app)
    assert other.get("/setup", follow_redirects=False).headers["location"] == "/login"
    tok = csrf(other, "/login")
    r = other.post("/setup", data={"csrf_token": tok, "username": "eve", "password": "p" * 9,
                                   "repeat": "p" * 9})
    assert r.status_code == 403
    with session_scope() as db:
        assert [u.username for u in db.query(User)] == ["asha"]


def test_setup_is_only_open_for_a_while(fresh):
    fresh.app.state.started -= 31 * 60
    page = fresh.get("/setup").text
    assert "Restart Coeus" in page and 'name="password"' not in page


def test_existing_users_never_see_setup(client):  # noqa: F811
    assert client.get("/setup", follow_redirects=False).headers["location"] == "/login"


def test_errors_are_pages_for_people_and_json_for_programs(client):  # noqa: F811
    login(client)
    page = client.get("/nowhere", headers={"accept": "text/html"})
    assert page.status_code == 404 and "nothing here" in page.text
    assert client.get("/api/nowhere").json() == {"detail": "Not Found"}
