"""ONVIF against a pretend camera, and cameras that take their streams from it."""
from __future__ import annotations

import socket
import time
from datetime import timedelta
from types import SimpleNamespace

import pytest

from coeus import feeds, report
from coeus.vision import onvif
from coeus.vision.stream import Look
from tests.onvif_camera import OnvifCamera
from tests.test_web import client  # noqa: F401 - a fixture

PW = "s3cret&<Pa ss"
PW_IN_URL = "s3cret%26%3CPa%20ss"


@pytest.fixture(autouse=True)
def quiet(monkeypatch):
    monkeypatch.setattr(onvif, "USUAL_PORTS", ())
    monkeypatch.setattr(onvif, "_is_open", lambda host, port, timeout=2.0: host == "127.0.0.1")


def ask(cam, password=PW, user="viewer", port=None):
    return onvif.ask("127.0.0.1", port or cam.port, user, password)


@pytest.mark.parametrize("habit", [
    {}, {"clock": timedelta(hours=5, minutes=30)}, {"clock": timedelta(days=-2400)},
    {"clock": timedelta(hours=8), "own_clock": True},
    {"login": "digest"}, {"login": "digest", "clock": timedelta(hours=-3)}, {"login": "none"},
    {"services": False}, {"picky": True}, {"picky": True, "login": "digest"}, {"picky": "all"},
    {"says_host": "10.99.0.1"}, {"says_host": "10.99.0.1", "says_port": 9},
    {"media": ("media2",)}, {"media": ("media", "media2")},
    {"media": ("media2",), "login": "digest", "clock": timedelta(hours=1)},
], ids=str)
def test_cameras_with_different_habits(habit):
    with OnvifCamera(**habit) as cam:
        main, small = ask(cam).streams()
        assert (main.width, main.height, small.width) == (2560, 1440, 640)
        assert main.uri == f"rtsp://viewer:{PW_IN_URL}@127.0.0.1:554/big?a=1&b=2"
        assert cam.wrong_logins <= 1


def test_wrong_password_is_tried_only_twice_at_most():
    for login in ("wsse", "digest"):
        with OnvifCamera(login=login, clock=timedelta(hours=1)) as cam:
            with pytest.raises(onvif.OnvifError) as err:
                ask(cam, password="wrong-one")
            assert err.value.kind == "login" and "refused this username" in str(err.value)
            assert cam.wrong_logins <= 2
            with pytest.raises(onvif.OnvifError) as err:
                ask(cam, user="", password="")
            assert "wants a username" in str(err.value)


def test_onvif_on_another_port(monkeypatch):
    with OnvifCamera() as cam:
        monkeypatch.setattr(onvif, "USUAL_PORTS", (9, cam.port))
        answer = ask(cam, port=10)
        assert answer.port == cam.port
        monkeypatch.setattr(onvif, "USUAL_PORTS", (9,))
        with pytest.raises(onvif.OnvifError) as err:
            ask(cam, port=10)
        assert err.value.kind == "port" and "port 10" in str(err.value)


def test_a_web_server_is_not_onvif():
    from http.server import BaseHTTPRequestHandler, HTTPServer
    import threading
    srv = HTTPServer(("127.0.0.1", 0), BaseHTTPRequestHandler)  # answers 501 to everything
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    with pytest.raises(onvif.OnvifError) as err:
        onvif.ask("127.0.0.1", srv.server_address[1], "a", "b")
    assert err.value.kind == "port"
    srv.shutdown()


def test_nothing_there(monkeypatch):
    monkeypatch.setattr(onvif, "_knock", lambda cam: "silent")
    monkeypatch.setattr(onvif, "USUAL_PORTS", (81,))
    with pytest.raises(onvif.OnvifError) as err:
        onvif.ask("192.0.2.9", 80, "a", "b")
    assert err.value.kind == "unreachable" and "Nothing answers at 192.0.2.9" in str(err.value)


def test_no_streams():
    with OnvifCamera(profiles=[("audio", "Sound", 0, 0, "")]) as cam:
        cam._GetStreamUri = lambda *a: None
        with pytest.raises(onvif.OnvifError) as err:
            ask(cam)
        assert err.value.kind == "stream"


@pytest.mark.parametrize("typed,found", [
    ("192.168.1.20", ("192.168.1.20", 80)), (" 192.168.1.20:8000 ", ("192.168.1.20", 8000)),
    ("http://cam.local:2020/onvif/device_service", ("cam.local", 2020)), ("fe80::1", None),
    ("[2001:db8::1]:81", ("2001:db8::1", 81)), ("rtsp://x:y@192.168.1.20:554/s", ("192.168.1.20", 554)),
    ("", None), ("a camera", None), ("1.2.3.4:999999", None)])
def test_what_people_type_as_address(typed, found):
    if found:
        assert onvif.tidy_host(typed, 80) == found
    else:
        with pytest.raises(onvif.OnvifError):
            onvif.tidy_host(typed, 80)


def test_stream_address_falls_back_to_the_real_one(monkeypatch):
    opened = {("192.168.1.20", 554)}
    monkeypatch.setattr(onvif, "_is_open", lambda h, p, timeout=2.0: (h, p) in opened)
    at = lambda uri: onvif._reachable(uri, "192.168.1.20")  # noqa: E731
    assert at("rtsp://10.0.0.5:8554/a?b=1") == "rtsp://192.168.1.20:554/a?b=1"  # wrong port as well
    opened = {("10.0.0.5", 554)}  # a recorder that hands out its cameras' own addresses
    assert at("rtsp://10.0.0.5/a") == "rtsp://10.0.0.5:554/a"
    opened = set()
    assert at("rtsp://0.0.0.0:554/a") == "rtsp://192.168.1.20:554/a"
    assert at("rtsp://192.168.1.20/a") == "rtsp://192.168.1.20:554/a"


def test_recorder_with_several_cameras():
    with OnvifCamera(profiles=[("a", "Yard", 1920, 1080, "V1"), ("a2", "Yard small", 640, 360, "V1"),
                               ("b", "Hall", 2560, 1440, "V2"), ("b2", "Hall small", 704, 576, "V2")
                               ]) as cam:
        answer = ask(cam)
        assert answer.sources == ["V1", "V2"]
        assert [p.token for p in answer.streams()] == ["a", "a2"]
        assert [p.token for p in answer.streams("V2")] == ["b", "b2"]


# --- In the app -------------------------------------------------------------------------------

@pytest.fixture()
def pictures(monkeypatch):
    """What each stream address shows."""
    import cv2
    import numpy as np
    from coeus.web import routes
    asked = []
    jpeg = cv2.imencode(".jpg", np.full((72, 128, 3), 90, np.uint8))[1].tobytes()

    def fake(url, ffmpeg):
        asked.append(url)
        return Look(None, "The camera refused the login for this stream.",
                    f"{url}: Server returned 401 Unauthorized") if "bad" in url else Look(jpeg, fps=15)
    monkeypatch.setattr(routes, "look", fake)
    return asked


def probe(client, cam, **data):
    from tests.test_web import csrf
    return client.post("/cameras/onvif-probe", headers={"X-CSRF-Token": csrf(client, "/cameras/new")},
                       data={"host": "127.0.0.1", "port": cam.port, "username": "viewer",
                             "password": PW, **data}).json()


def save(client, cam, **data):
    from tests.test_web import CAM, csrf
    return client.post("/cameras/save", data={
        "csrf_token": csrf(client, "/cameras/new"), **CAM, "archive_enabled": "", "feed": "onvif",
        "onvif_host": "127.0.0.1", "onvif_port": cam.port, "onvif_user": "viewer",
        "onvif_password": PW, **data})


def camera():
    from coeus.db import session_scope
    from coeus.models import Camera
    with session_scope() as db:
        return db.get(Camera, 1)


def test_button_shows_a_picture_and_no_password(client, pictures):
    from tests.test_web import login
    login(client)
    with OnvifCamera() as cam:
        j = probe(client, cam)
        assert j["ok"] and j["main"] == {"width": 2560, "height": 1440} and j["report"] == ""
        assert j["small"]["width"] == 640 and j["preview"].startswith("data:image/jpeg")
        assert "s3cret" not in str(j) and PW_IN_URL in pictures[0]


def test_saved_password_goes_only_to_the_same_camera(client, pictures):
    from tests.test_web import login
    login(client)
    with OnvifCamera() as cam, OnvifCamera(host="127.0.0.2") as other:
        assert "Saved camera" in save(client, cam).text
        c = camera()
        assert (c.feed, c.onvif_password, c.onvif_error) == ("onvif", PW, "")
        assert c.rtsp_url.endswith("/big?a=1&b=2") and "/small" in c.sub_rtsp_url
        assert probe(client, cam, password="", camera_id="1")["ok"]
        assert not probe(client, cam, password="")["ok"]  # which camera?
        for wrong in ({"host": "127.0.0.2", "port": other.port}, {"username": "admin"}):
            j = probe(client, cam, password="", camera_id="1", **wrong)
            assert not j["ok"] and "type" in j["error"].lower()
        r = save(client, other, id="1", onvif_password="", onvif_host="127.0.0.2")
        assert "type the camera&#39;s password again" in r.text
        assert other.calls == [] and camera().onvif_host == "127.0.0.1"
        # Nothing changed: the camera isn't asked again.
        n = len(cam.calls)
        save(client, cam, id="1", onvif_password="")
        assert len(cam.calls) == n and camera().rtsp_url


def test_form_never_shows_the_password(client, pictures):
    from tests.test_web import login
    login(client)
    with OnvifCamera() as cam:
        save(client, cam)
        page = client.get("/cameras/1/edit").text
        assert "s3cret" not in page and 'value="onvif" checked' in page
        assert "s3cret" not in client.get("/cameras").text


def test_saving_while_the_camera_is_off(client, pictures):
    from tests.test_web import login
    login(client)
    with OnvifCamera() as cam:
        port = cam.port
    r = save(client, SimpleNamespace(port=port))
    assert "Its streams aren&#39;t known yet" in r.text and "asks again by itself" in r.text
    assert "data-report=" in r.text and camera().onvif_error.startswith("port:")
    assert "No stream" in client.get("/cameras").text
    j = client.get("/api/cameras/1/report").json()
    assert f":{port}/onvif/device_service" in j["report"] and "s3cret" not in j["report"]
    # It comes back: the next look finds the streams.
    with OnvifCamera(port=port):
        rt = client.app.state.runtime
        rt.feeds.check()
        assert camera().rtsp_url and camera().onvif_error == ""


def test_asked_again_when_a_stream_fails(client, pictures):
    from tests.test_web import login
    login(client)
    rt = client.app.state.runtime
    with OnvifCamera() as cam:
        save(client, cam)
        n = len(cam.calls)
        rt.feeds.check()
        assert len(cam.calls) == n  # all is well
        cam.profiles[-1] = ("moved", "Main", 2560, 1440, "V1")
        rt.feeds.failed(1)
        rt.feeds.check()
        assert "/moved" in camera().rtsp_url
        # A refused login is left alone for hours, so that the camera doesn't lock the account.
        cam.password = "changed"
        rt.feeds.failed(1)
        rt.feeds.check(time.time() + 100)
        assert camera().onvif_error.startswith("login:") and camera().rtsp_url
        n = len(cam.calls)
        rt.feeds.check(time.time() + 3600)
        assert len(cam.calls) == n
        rt.feeds.check(time.time() + 7 * 3600)
        assert len(cam.calls) > n


def test_recorder_in_trouble_asks_the_camera(client, pictures):
    rec = SimpleNamespace(error="gone", ok_since=0.0, down_since=time.time() - 60)
    rt = SimpleNamespace(recorders=SimpleNamespace(recorders={1: rec}),
                         monitors=SimpleNamespace(get=lambda i: None))
    from coeus.models import Camera
    from coeus.recorder import NO_ROOM
    cam = Camera(id=1, rtsp_url="rtsp://x", onvif_error="")
    f = feeds.Feeds(rt)
    assert f._in_trouble(cam, time.time())
    rec.error = NO_ROOM
    assert not f._in_trouble(cam, time.time())


def test_typed_addresses_stay_as_they_are(client, pictures):
    from tests.test_web import login
    login(client)
    save(client, SimpleNamespace(port=80), feed="rtsp", rtsp_url="rtsp://a:b@192.0.2.1/x",
         onvif_host="")
    assert (camera().feed, camera().rtsp_url) == ("rtsp", "rtsp://a:b@192.0.2.1/x")
    client.app.state.runtime.feeds.failed(1)
    client.app.state.runtime.feeds.check()
    assert camera().rtsp_url == "rtsp://a:b@192.0.2.1/x"


def test_another_camera_behind_the_same_name_is_not_public(client, pictures):
    """Public belongs to what the camera shows."""
    from coeus.models import Camera
    a = Camera(feed="onvif", onvif_host="h", onvif_port=80, onvif_source="V1", rtsp_url="rtsp://1")
    b = Camera(feed="onvif", onvif_host="h", onvif_port=80, onvif_source="V1", rtsp_url="rtsp://2")
    c = Camera(feed="onvif", onvif_host="h", onvif_port=80, onvif_source="V2", rtsp_url="rtsp://1")
    assert feeds.identity(a) == feeds.identity(b) != feeds.identity(c)


# --- Reports ----------------------------------------------------------------------------------

def test_report_tells_what_was_tried(client, pictures):
    from tests.test_web import login
    login(client)
    with OnvifCamera(login="digest", clock=timedelta(hours=2), says_host="10.99.0.1") as cam:
        j = probe(client, cam, password="Wr0ng&one")
        assert not j["ok"] and j["kind"] == "login"
        for part in ("Coeus built from source", "HTTP 401", "asks for a Digest login", "clock is 1:59",
                     f"port {cam.port}", "Coeus asks from 127.0.0.1", "GetProfiles"):
            assert part in j["report"], part
        assert "Wr0ng" not in j["report"]
        cam.profiles = [("bad", "Main", 1920, 1080, "V1")]
        j = probe(client, cam)
        assert j["ok"] and not j["preview"] and "refused the login" in j["error"]
        assert "Example, EX-100, 1.2.3" in j["report"] and "401 Unauthorized" in j["report"]
        assert "s3cret" not in j["report"] and "SN998877" not in j["report"]


@pytest.mark.parametrize("text", [
    "rtsp://admin:hunter2x@192.168.1.20:554/s", "rtsp://admin:p@ss:hunter2x@cam/s",
    "http://cam/cgi?user=admin&password=hunter2x&channel=1", "rtsp://cam/user=a_password=hunter2x_ch=1",
    "<ns:Password Type='x'>hunter2x</ns:Password>", "<Username>hunter2x</Username>",
    "Authorization: Bearer hunter2xhunter2x", 'Authorization: Digest username="hunter2x", nonce="x"',
    '{"refresh_token": "hunter2x", "a": 1}', "client_secret=hunter2x", "token: hunter2x",
    "ya29.hunter2xAAAAAA", "code 1//hunter2xAAAAAAA", "GOCSPX-hunter2x", "key AIzahunter2xhunter2xhunter2x",
    "Incorrect API key provided: sk-proj-hunter2xAAAA", "https://x/?code=hunter2x&state=hunter2x",
    "http://nas/api/hooks/hunter2x?wait=false", "http://ha/api/webhook/hunter2x",
    "eyJhunter2x.eyJhunter2x.hunter2x", "dckr_pat_hunter2xAAAA"])
def test_clean_takes_secrets_out(text):
    assert "hunter2x" not in report.clean(text) and report.GONE in report.clean(text)


def test_clean_knows_saved_secrets_in_any_form(client):
    from coeus import settings_store as ss
    from coeus.db import session_scope
    from coeus.models import Automation, Camera, YouTubeAccount
    with session_scope() as db:
        db.add_all([Camera(name="a", onvif_password="pa ss/1&2", rtsp_url="rtsp://u:in%20url@h/x"),
                    YouTubeAccount(name="y", client_config={"installed": {"client_id": "public-id",
                                                                         "client_secret": "gsecret"}},
                                   credentials={"token": "gtoken", "refresh_token": "grefresh"}),
                    Automation(name="t", token="hooktoken")])
        ss.set_(db, "mail.password", "mailpw")
        ss.set_(db, "ha.token", "hatoken")
        ss.set_(db, "llm.configs", {"openai": {"api_key": "aikey", "model": "m"}})
    with session_scope() as db:
        known = report.known_secrets(db)
    text = report.build("x", "pa ss/1&2 pa%20ss%2F1%262 pa ss/1&amp;2 in%20url gsecret", [
        "gtoken grefresh", "hooktoken mailpw hatoken aikey public-id"], known)
    for gone in ("pa ss", "pa%20ss", "in%20url", "gsecret", "gtoken", "grefresh", "hooktoken",
                 "mailpw", "hatoken", "aikey"):
        assert gone not in text, gone
    assert "public-id" in text
    assert report.clean("port 1 of 1", ["1x"]) == "port 1 of 1"


def test_other_tests_have_a_report(client, pictures, monkeypatch):
    from coeus.db import session_scope
    from coeus.models import ArchiveJob
    from tests.test_web import csrf, login
    login(client)
    head = {"X-CSRF-Token": csrf(client, "/cameras/new")}
    j = client.post("/cameras/test-stream", headers=head,
                    data={"url": "rtsp://me:topsecret@cam/bad"}).json()
    assert "refused the login" in j["error"] and "topsecret" not in j["report"] + j["error"]
    with session_scope() as db:
        db.add(ArchiveJob(camera_folder="Front Door", day="2025-05-16", part=1, parts=1,
                          status="failed", error="Google said token=abcdef12345 is bad", segments=[]))
    j = client.get("/api/jobs/1/report").json()
    assert "Backing up to YouTube" in j["report"] and "abcdef12345" not in j["report"]
    assert "/api/jobs/1/report" in client.get("/jobs").text
    s = socket.socket()
    s.bind(("127.0.0.1", 0))  # nobody listens here
    r = client.post("/settings", data={"csrf_token": csrf(client, "/settings"), "then": "mail",
                                       "mail__host": "127.0.0.1", "mail__port": s.getsockname()[1],
                                       "mail__security": "none", "mail__to": "me@example.com",
                                       "mail__user": "me", "mail__password": "mailsecret"})
    s.close()
    assert "data-report=" in r.text and "Connecting to 127.0.0.1" in r.text
    assert "mailsecret" not in r.text
    assert "data-report=" not in client.get("/settings").text  # shown once
    # Reports are for admins.
    client.post("/logout", data={"csrf_token": csrf(client, "/settings")})
    assert client.get("/api/jobs/1/report", follow_redirects=False).status_code in (303, 401, 403)
