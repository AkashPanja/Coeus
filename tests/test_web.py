import re
from datetime import datetime

import pytest
from fastapi.testclient import TestClient

from tests.conftest import make_segment


@pytest.fixture
def client(settings, recordings):
    from coeus.security import throttle
    throttle._fails.clear()
    make_segment(recordings, "Front Door", datetime(2025, 5, 16, 12, 27, 34))
    from coeus.main import create_app
    app = create_app(settings)
    with TestClient(app) as c:
        yield c


def csrf(client, path="/login"):
    html = client.get(path).text
    return re.search(r'name="csrf_token" value="([^"]+)"', html).group(1)


def login(client, password="secret-pass", username="admin"):
    tok = csrf(client)
    return client.post("/login", data={"username": username, "password": password,
                                       "csrf_token": tok, "next": "/"}, follow_redirects=False)


def test_redirects_to_login_when_anonymous(client):
    r = client.get("/cameras", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].startswith("/login")
    assert client.get("/api/status").status_code == 401
    assert client.get("/healthz").json() == {"ok": True}


def test_login_logout_and_bad_password(client):
    assert "Invalid username or password" in login(client, "wrong").text
    r = login(client)
    assert r.status_code == 303 and r.headers["location"] == "/"
    assert "Add your first camera" in client.get("/").text
    tok = csrf(client, "/")
    client.post("/logout", data={"csrf_token": tok})
    assert client.get("/", follow_redirects=False).status_code == 303


def test_lockout_after_failures(client):
    for _ in range(5):
        login(client, "nope")
    assert "Too many failed attempts" in login(client).text


def test_post_without_csrf_rejected(client):
    login(client)
    assert client.post("/persons", data={"name": "X"}).status_code == 403


def test_all_pages_render(client):
    login(client)
    for path in ["/", "/cameras", "/cameras/new", "/recordings", "/recordings/Front Door",
                 "/jobs", "/persons", "/automations", "/automations/new", "/rules", "/rules/new",
                 "/gate", "/system", "/cameras/new?source=coeus", "/events", "/settings", "/users",
                 "/youtube", "/youtube/new", "/library", "/library?path=Front Door"]:
        r = client.get(path)
        assert r.status_code == 200, (path, r.text[:300])


def add_account(name="Home"):
    from coeus.db import session_scope
    from coeus.models import YouTubeAccount
    with session_scope() as db:
        a = YouTubeAccount(name=name, client_config={"installed": {"client_id": "c1"}},
                           credentials={"token": "x"})
        db.add(a)
        db.flush()
        return a.id


CAM = {"name": "Front Door", "recording_folder": "Front Door", "rtsp_url": "",
       "archive_enabled": "on", "yt_privacy": "unlisted", "yt_title_template": "{camera} {date}",
       "face_mode": "local", "detect_fps": "5", "cooldown_s": "30"}


def test_archiving_requires_an_account(client):
    login(client)
    tok = csrf(client, "/cameras/new")
    r = client.post("/cameras/save", data={"csrf_token": tok, **CAM}, follow_redirects=False)
    assert r.headers["location"] == "/youtube/new?next=/cameras/1/edit"  # none exist: create
    page = client.get("/youtube/new?next=/cameras/1/edit").text
    assert "there is no YouTube account yet" in page and 'value="/cameras/1/edit"' in page
    aid = add_account()
    r = client.post("/cameras/save", data={"csrf_token": tok, "id": "1", **CAM})
    assert "choose which YouTube account" in r.text  # exists but not chosen
    r = client.post("/cameras/save", data={"csrf_token": tok, "id": "1", **CAM,
                                           "yt_account_id": str(aid)})
    assert "Saved camera Front Door" in r.text


def test_recordings_quick_add_asks_for_account(client):
    login(client)
    tok = csrf(client, "/recordings")
    assert "Add a YouTube account" in client.get("/recordings").text
    aid = add_account()
    page = client.get("/recordings").text
    assert "Back up to Home" in page
    r = client.post("/recordings/Front Door/add", data={"csrf_token": tok,
                                                       "yt_account_id": str(aid)})
    assert "backed up every night to Home" in r.text


def test_a_camera_can_join_the_wall_without_backup(client):
    login(client)
    tok = csrf(client, "/recordings")
    r = client.post("/recordings/Front Door/add", data={"csrf_token": tok})
    assert "Front Door is on the wall now." in r.text
    assert '"recorded": true' in client.get("/").text


def test_account_connect_and_test_flow(client, monkeypatch):
    from coeus.youtube import uploader as yt
    monkeypatch.setattr(yt, "finish_authorization",
                        lambda cfg, verifier, pasted: {"token": "t", "refresh_token": "r"})
    monkeypatch.setattr(yt, "test_credentials", lambda creds, cb=None: {
        "ok": True, "detail": "Connected to channel “Home Cams”", "channel_title": "Home Cams",
        "channel_id": "UC1"})
    login(client)
    tok = csrf(client, "/youtube/new")
    cj = ('{"installed": {"client_id": "abc.apps.googleusercontent.com", "client_secret": "s",'
          ' "auth_uri": "https://accounts.google.com/o/oauth2/auth",'
          ' "token_uri": "https://oauth2.googleapis.com/token"}}')
    r = client.post("/youtube/new", data={"csrf_token": tok, "name": "Home", "client_json": cj,
                                          "next": "/cameras/new?folder=Front Door"},
                    follow_redirects=False)
    assert r.headers["location"].startswith("/youtube/1/connect?next=/cameras/new%3Ffolder")
    page = client.get(r.headers["location"]).text
    assert "accounts.google.com" in page
    r = client.post("/youtube/1/connect", data={"csrf_token": tok, "next": "/cameras/new?folder=Front Door",
                                                "redirect_url": "http://localhost:1/?code=4/x"},
                    follow_redirects=False)
    assert r.headers["location"] == "/cameras/new?folder=Front%20Door"
    assert "Home Cams" in client.get("/youtube").text
    j = client.post("/youtube/1/test", headers={"X-CSRF-Token": tok,
                                               "Accept": "application/json"}).json()
    assert j["ok"] and j["quota"] == "0/100 uploads today"
    # second account can reuse the first one's OAuth client (shared quota)
    r = client.post("/youtube/new", data={"csrf_token": tok, "name": "Office",
                                          "reuse_from": "1"}, follow_redirects=False)
    assert r.headers["location"].startswith("/youtube/2/connect")


def test_library_picker(client, settings):
    login(client)
    page = client.get("/library").text
    assert "Found for you" in page and "Front Door" in client.get("/library?path=").text
    tok = csrf(client, "/library")
    r = client.post("/library/select", data={"csrf_token": tok, "path": "Front Door"})
    assert "single camera folder" in r.text  # picked a camera: parent (the mount) is used
    r = client.post("/library/select", data={"csrf_token": tok, "path": "../.."})
    assert "outside the mounted" in r.text


def test_camera_rule_and_settings_flow(client):
    login(client)
    tok = csrf(client, "/cameras/new")
    aid = add_account()
    r = client.post("/cameras/save", data={"csrf_token": tok, **CAM, "yt_account_id": str(aid)})
    assert r.status_code == 200 and "Saved camera Front Door" in r.text
    assert "create camera" not in client.get("/recordings").text

    r = client.post("/api/cameras/1/regions", json={"regions": [
        {"name": "gate", "kind": "include", "points": [[0, 0], [0.5, 0], [0.5, 0.5]],
         "min_motion_ratio": 0.02}]}, headers={"X-CSRF-Token": tok})
    assert [z["name"] for z in r.json()["regions"]] == ["gate"]

    r = client.post("/persons", data={"csrf_token": tok, "name": "Alex"})
    assert "Alex" in r.text

    r = client.post("/rules/save", data={
        "csrf_token": tok, "name": "Known at gate", "enabled": "on",
        "event_types": ["face_known"], "camera_ids": ["1"], "zone_names": ["gate"],
        "person_ids": ["1"], "days": ["0", "6"], "time_start": "22:00", "time_end": "06:00",
        "cooldown_s": "60", "actions": '[{"type": "webhook", "url": "http://127.0.0.1:9/x"}]'})
    assert "Saved alert Known at gate" in r.text
    r = client.post("/rules/save", data={"csrf_token": tok, "name": "Bad", "actions": "{nope"})
    assert "The actions could not be read" in r.text

    r = client.post("/settings", data={"csrf_token": tok, "archive__schedule_time": "02:15",
                                       "ai_provider": "anthropic", "ai_anthropic_key": "sk-ant-123456789",
                                       "ai_openai_key": "sk-other-987654321",
                                       "faces__threshold": "0.4"})
    assert "Settings saved" in r.text
    page = client.get("/settings").text
    assert "sk-ant-123456789" not in page and "6789" in page and "sk-other-987654321" not in page
    provider = client.app.state.runtime.llm()
    assert (provider.name, provider.api_key) == ("anthropic", "sk-ant-123456789")
    # Switching keeps the other key; saving without typing a key keeps it too.
    client.post("/settings", data={"csrf_token": tok, "ai_provider": "openai"})
    provider = client.app.state.runtime.llm()
    assert (provider.name, provider.api_key) == ("openai", "sk-other-987654321")
    client.post("/settings", data={"csrf_token": tok, "ai_provider": "openai",
                                   "ai_openai_forget": "on"})
    assert client.app.state.runtime.llm().api_key == ""
    client.post("/settings", data={"csrf_token": tok, "ai_provider": "none"})
    assert client.app.state.runtime.llm() is None
    assert 'value="02:15"' in page


def test_archive_queue_from_recordings(client, settings):
    login(client)
    tok = csrf(client, "/recordings/Front Door")
    aid = add_account()
    client.post("/recordings/Front Door/add", data={"csrf_token": tok, "yt_account_id": str(aid)})
    r = client.post("/recordings/Front Door/2025-05-16/archive", data={"csrf_token": tok})
    assert r.status_code == 200 and "Queued 1 part(s)" in r.text
    assert "Front Door" in client.get("/jobs").text


def test_only_one_camera_watched_live(client):
    login(client)
    tok = csrf(client, "/cameras/new")
    base = {**CAM, "archive_enabled": "", "monitor_enabled": "on", "rtsp_url": "rtsp://x/1"}
    client.post("/cameras/save", data={"csrf_token": tok, **base})
    r = client.post("/cameras/save", data={"csrf_token": tok, **base, "name": "Street"})
    assert "Live watching moved from Front Door to Street" in r.text
    from coeus.db import session_scope
    from coeus.models import Camera
    with session_scope() as db:
        assert [c.name for c in db.query(Camera).filter(Camera.monitor_enabled)] == ["Street"]


def test_event_filter_takes_the_empty_choices_of_its_form(client):
    """The form sends every field, also the ones left on "every camera" and "anyone"."""
    login(client)
    r = client.get("/events?camera=&type=motion&person=&day=")
    assert r.status_code == 200 and "Nothing matches" in r.text
    assert client.get("/events?camera=1&type=&person=2&day=2025-05-16").status_code == 200


def test_a_mistyped_address_gets_a_page(client):
    login(client)
    r = client.get("/persons/abc", headers={"Accept": "text/html"})
    assert r.status_code == 404 and "nothing here" in r.text
    assert client.get("/api/timeline?day=x").status_code in (400, 422)


def test_ai_that_cannot_start_says_why(client):
    login(client)
    r = client.post("/settings", data={"csrf_token": csrf(client, "/settings"), "then": "ai",
                                       "ai_provider": "custom"})
    assert "it needs an address and the name of a model" in r.text


def test_wrong_google_file_keeps_the_name(client):
    login(client)
    r = client.post("/youtube/new", data={"csrf_token": csrf(client, "/youtube/new"),
                                          "name": "Home & garden", "client_json": "not json"})
    assert "paste all of it" in r.text and 'value="Home &amp; garden"' in r.text


def _cam(**changes):
    from coeus.db import session_scope
    from coeus.models import Camera
    with session_scope() as db:
        cam = db.query(Camera).one()
        for k, v in changes.items():
            setattr(cam, k, v)
        return cam.yt_public


def test_a_camera_becomes_public_only_after_the_warning(client):
    login(client)
    aid = add_account()
    tok = csrf(client, "/cameras/new")
    data = {"csrf_token": tok, **CAM, "yt_account_id": str(aid)}
    client.post("/cameras/save", data=data)
    assert _cam() is False                                   # private unless someone asks
    data |= {"id": "1", "yt_visibility": "public"}
    r = client.post("/cameras/save", data=data, follow_redirects=False)
    assert r.headers["location"] == "/cameras/1/public" and _cam() is False
    page = client.get("/cameras/1/public").text
    assert "Anyone on the internet" in page
    client.post("/cameras/1/public", data={"csrf_token": tok})  # box not ticked
    assert _cam() is False
    assert client.post("/cameras/1/public", data={"sure": "on"}).status_code == 403  # no CSRF
    r = client.post("/cameras/1/public", data={"csrf_token": tok, "sure": "on"})
    assert _cam() is True and "are public from now on" in r.text
    for path in ("/recordings", "/cameras"):
        assert 'badge public"' in client.get(path).text, path
    r = client.post("/cameras/save", data=data, follow_redirects=False)  # other edits keep it
    assert r.headers["location"] == "/cameras" and _cam() is True
    client.post("/cameras/save", data={k: v for k, v in data.items() if k != "yt_visibility"})
    assert _cam() is False                                   # nothing said: private
    _cam(yt_public=True)
    client.post("/cameras/save", data=data | {"yt_visibility": "private"})
    assert _cam() is False and 'badge public"' not in client.get("/recordings").text


def test_public_is_asked_again_when_the_camera_shows_something_else(client):
    login(client)
    aid = add_account()
    tok = csrf(client, "/cameras/new")
    data = {"csrf_token": tok, **CAM, "yt_account_id": str(aid), "yt_visibility": "public"}
    client.post("/cameras/save", data=data)
    client.post("/cameras/1/public", data={"csrf_token": tok, "sure": "on"})
    r = client.post("/cameras/save", data=data | {"id": "1", "recording_folder": "Living Room"},
                    follow_redirects=False)
    assert r.headers["location"] == "/cameras/1/public" and _cam() is False


def test_only_an_admin_makes_a_camera_public(client):
    from coeus.db import session_scope
    from coeus.models import Camera, User
    from coeus.security import hash_password
    login(client)
    with session_scope() as db:
        db.add(Camera(name="Front Door", recording_folder="Front Door"))
        db.add(User(username="viewer", password_hash=hash_password("viewer-pass"), session_key="k", all_cameras=True))
    tok = csrf(client, "/")
    client.post("/logout", data={"csrf_token": tok})
    login(client, "viewer-pass", username="viewer")
    tok = csrf(client, "/")
    assert client.get("/cameras/1/public").status_code == 403
    r = client.post("/cameras/1/public", data={"csrf_token": tok, "sure": "on"})
    assert r.status_code == 403 and _cam() is False


def test_the_queue_shows_what_is_public(client):
    from coeus.db import session_scope
    from coeus.models import ArchiveJob, Camera
    login(client)
    with session_scope() as db:
        db.add(Camera(name="Street", recording_folder="Street", yt_public=True))
        db.add(ArchiveJob(camera_folder="Street", day="2025-05-15", status="done", video_id="v",
                          visibility="public"))
        db.add(ArchiveJob(camera_folder="Street", day="2025-05-16", status="pending"))
    page = client.get("/jobs").text
    assert page.count("Will be public") == 1 and page.count('badge public">Public') == 1


def test_shows_which_version_runs(client, monkeypatch):
    from coeus.version import text
    login(client)
    monkeypatch.delenv("COEUS_VERSION", raising=False)
    monkeypatch.delenv("COEUS_BUILT", raising=False)
    assert "built from source" in client.get("/system").text and text() == "built from source"
    monkeypatch.setenv("COEUS_VERSION", "abc1234")
    monkeypatch.setenv("COEUS_BUILT", "2026-12-27T14:00:00+00:00")
    page = client.get("/system").text
    assert "abc1234" in page and "27 Dec 2026, " in page
    assert text() == "abc1234, built 2026-12-27 14:00 UTC"


def test_a_camera_that_keeps_no_copy(client):
    login(client)
    tok = csrf(client, "/cameras/new")
    data = {"csrf_token": tok, **CAM, "source": "upload", "rtsp_url": "rtsp://192.0.2.1/s",
            "recording_folder": ""}
    data.pop("archive_enabled")
    r = client.post("/cameras/save", data=data)
    assert "starts recording this camera once it has one" in r.text  # no account yet
    aid = add_account()
    client.post("/cameras/save", data=data | {"id": "1", "yt_account_id": str(aid)})
    from coeus.db import session_scope
    from coeus.models import ArchiveJob, Camera
    with session_scope() as db:
        cam = db.query(Camera).one()
        assert (cam.source, cam.upload_only, cam.archive_enabled) == ("coeus", True, True)
        db.add(ArchiveJob(camera_folder=cam.recording_folder, day="2025-05-16", status="done",
                          video_id="v", confirmed="yes", cleaned=True))
    page = client.get("/recordings").text
    assert "Waiting for YouTube" in page and "no copy here" in page
    days = client.get(f"/recordings/{CAM['name']}").text
    assert "No longer kept here" in days and "Backed up" in days and "Back up now" not in days
    assert "files here are deleted" in client.get("/jobs").text
    assert '"passing": true' in client.get("/").text
    client.post("/cameras/save", data=data | {"id": "1", "source": "folder"})
    with session_scope() as db:
        assert not db.query(Camera).one().upload_only


def test_title_preview(client):
    login(client)
    get = lambda **q: client.get("/api/title-preview", params=q).json()  # noqa: E731
    j = get(camera="Porch", name="Sky", prefix="[Home]", date_format="DD MMM YYYY")
    assert j["ok"] and j["title"].startswith("[Home] Sky — ") and j["added"] == ""
    j = get(camera="Porch", pattern="Nice view")
    assert j["title"].startswith("Nice view · ") and j["title"].endswith(j["added"])
    assert "doesn't know" in get(pattern="{colour}")["problem"]
    assert get(general="1", pattern="{camera} {date} {part}", date_format="YYYY-MM-DD",
               prefix="Hi")["title"].startswith("Hi Front Door 2")


def test_title_choices_are_checked_and_saved(client):
    from coeus import settings_store as ss
    from coeus.db import session_scope
    from coeus.models import Camera
    login(client)
    tok = csrf(client, "/settings")
    r = client.post("/settings", data={"csrf_token": tok, "names__pattern": "{nope}"})
    assert "can&#39;t be used" in r.text
    client.post("/settings", data={"csrf_token": tok, "names__prefix": "Home",
                                   "archive__max_tries": "99", "recorder__delete_rule": "age"})
    r = client.post("/settings", data={"csrf_token": tok, "recorder__delete_rule": "all"})
    assert "Invalid value" in r.text
    with session_scope() as db:
        assert ss.get(db, "names.prefix") == "Home" and "{camera}" in ss.get(db, "names.pattern")
        assert ss.get(db, "archive.max_tries") == 20 and ss.get(db, "recorder.delete_rule") == "age"
    r = client.post("/cameras/save", data={"csrf_token": tok, **CAM, "yt_prefix": "<"})
    assert "title can&#39;t be used" in r.text
    with session_scope() as db:
        assert db.query(Camera).count() == 0


def test_the_queue_moves_without_a_reload(client, monkeypatch):
    from coeus.db import session_scope
    from coeus.jobs import archive
    from coeus.models import ArchiveJob
    login(client)
    assert client.get("/api/jobs").json()["progress"] == {}
    with session_scope() as db:
        db.add(ArchiveJob(camera_folder="Street", day="2025-05-16", status="uploading"))
        db.add(ArchiveJob(camera_folder="Street", day="2025-05-17", status="pending", failures=2,
                          error="try 2 failed: x"))
        db.add(ArchiveJob(camera_folder="Street", day="2025-05-18", status="failed"))
    monkeypatch.setattr(archive, "PROGRESS", {1: {"step": "uploading", "pct": 43.2, "left": 600}})
    page = client.get("/jobs").text
    assert 'data-job="1"' in page and "43%" in page and page.count(">Try again<") == 2
    state = client.get("/api/jobs").json()
    assert state["progress"]["1"]["pct"] == 43.2 and state["state"] in page
    monkeypatch.setattr(archive, "run_worker", lambda s: None)
    client.post("/jobs/retry-failed", data={"csrf_token": csrf(client, "/jobs")})
    assert client.get("/api/jobs").json()["state"] != state["state"]
    with session_scope() as db:
        assert [(j.status, j.failures) for j in db.query(ArchiveJob).order_by(ArchiveJob.id)] == [
            ("uploading", 0), ("pending", 0), ("pending", 0)]


def test_newer_version(client, monkeypatch):
    import httpx

    from coeus import updates
    from coeus.db import session_scope
    login(client)
    asked = []
    tags = [{"name": "latest", "digest": "b"}, {"name": "bbbbbbb", "digest": "b"},
            {"name": "aaaaaaa", "digest": "a"}]

    def answer(url, **kw):
        asked.append(url)
        return httpx.Response(200, json={"results": tags}, request=httpx.Request("GET", url))
    monkeypatch.setattr(httpx, "get", answer)
    monkeypatch.delenv("COEUS_VERSION", raising=False)
    updates.look()
    assert asked == []                                # built from source: nothing to compare
    monkeypatch.setenv("COEUS_VERSION", "aaaaaaa")
    updates.look()
    for path in ("/system", "/settings"):
        assert "Version bbbbbbb is out" in client.get(path).text
    monkeypatch.setenv("COEUS_VERSION", "bbbbbbb")    # updated: the old answer is void
    assert "is out" not in client.get("/system").text
    updates.look()
    assert "is out" not in client.get("/system").text
    monkeypatch.setattr(httpx, "get", lambda *a, **k: (_ for _ in ()).throw(OSError("offline")))
    updates.look()                                    # no internet is no problem
    client.post("/settings", data={"csrf_token": csrf(client, "/settings")})  # box not ticked
    monkeypatch.setattr(httpx, "get", answer)
    asked.clear()
    updates.look()
    assert asked == []
    with session_scope() as db:
        assert updates.newer(db) == ""
