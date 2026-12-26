"""Making an automation in the browser, and its address."""
import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import numpy as np
import pytest

from coeus.db import session_scope
from coeus.models import Automation, Camera, GateCheck, Person, Zone
from tests.test_automations import ALEX, Backend
from tests.test_web import client, csrf, login  # noqa: F401  (client is a fixture)

HOOK = json.dumps([{"type": "webhook", "method": "POST", "url": "http://192.0.2.1/open"}])
FORM = {"name": "Bell", "enabled": "on", "trigger": "webhook", "camera_id": "1", "region": "1",
        "person_ids": "1", "actions": HOOK, "method": "local", "window_s": "2", "cooldown_s": "0"}


@pytest.fixture
def ready(client):  # noqa: F811
    login(client)
    with session_scope() as db:
        db.add_all([Camera(id=1, name="Front Door", rtsp_url="rtsp://x/1"),
                    Camera(id=2, name="Street", rtsp_url="rtsp://x/2"), Person(id=1, name="Alex"),
                    Zone(id=1, camera_id=1, name="Doorstep",
                         points=[[.2, .2], [.8, .2], [.8, .8], [.2, .8]]),
                    Zone(id=2, camera_id=2, name="Pavement", points=[[0, 0], [1, 0], [1, 1]])])
    return client


def save(client, **form):  # noqa: F811
    data = {"csrf_token": csrf(client, "/users"), **FORM, **form}
    return client.post("/automations/save", data={k: v for k, v in data.items() if v is not None})


def test_each_automation_gets_its_own_address(ready):
    page = save(ready).text
    assert "Saved Bell." in page
    save(ready, name="Second", camera_id="2", region="2")
    with session_scope() as db:
        a, b = db.query(Automation).order_by(Automation.id)
        assert a.token != b.token and len(a.token) > 25
        assert (a.region_id, b.region_id, a.person_ids, a.everyone) == (1, 2, [1], False)
    assert f"/api/hooks/{a.token}" in page and "wait=false" in page
    assert ready.post("/api/hooks/wrong").status_code == 404
    listing = ready.get("/automations").text
    assert "Front Door, Doorstep" in listing and "Alex" in listing


@pytest.mark.parametrize("change,words", [
    ({"region": ""}, "Choose a region"), ({"region": "2"}, "Choose a region"),
    ({"camera_id": "9"}, "Choose a camera"), ({"name": " "}, "Give it a name"),
    ({"actions": "[]"}, "Choose what to call"), ({"actions": "{nope"}, "could not be read"),
    ({"actions": '[{"type": "webhook", "url": "gate"}]'}, "full address"),
    ({"actions": '[{"type": "homeassistant", "service": "open"}]'}, "switch.turn_on"),
    ({"window_s": "abc"}, "could not be read"),
])
def test_what_is_missing_is_said(ready, change, words):
    assert words in save(ready, **change).text
    with session_scope() as db:
        assert db.query(Automation).count() == 0


def test_whole_picture_and_nobody_have_to_be_chosen(ready):
    save(ready, region="whole", person_ids=None)
    with session_scope() as db:
        a = db.query(Automation).one()
        assert a.region_id is None and not a.region_gone and a.person_ids == []
    assert "Nobody is allowed yet" in ready.get("/automations").text


def test_walking_in_needs_live_watching(ready):
    r = save(ready, trigger="person")
    assert "Front Door is now watched live" in r.text
    r = save(ready, name="Street one", trigger="person", camera_id="2", region="2")
    assert "only 1 camera at a time" in r.text
    assert "watched live, so" in ready.get("/automations").text.replace("&#39;", "'")


def test_bell_to_gate_end_to_end(ready, monkeypatch):
    """Home Assistant calls Coeus, Coeus sees Alex at the door and calls Home Assistant."""
    got = []

    class HomeAssistant(BaseHTTPRequestHandler):
        def do_POST(self):
            got.append((self.path, self.rfile.read(int(self.headers["Content-Length"]))))
            self.send_response(200)
            self.end_headers()

        def log_message(self, *a):
            pass
    server = HTTPServer(("127.0.0.1", 0), HomeAssistant)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    save(ready, actions=json.dumps([{
        "type": "webhook", "method": "POST", "body": {"who": "{person}", "at": "{region}"},
        "url": f"http://127.0.0.1:{server.server_port}/api/webhook/open-gate"}]))
    rt = ready.app.state.runtime
    rt.gallery.load([(1, "Alex", ALEX.tobytes())])
    monkeypatch.setattr(rt, "face_backend", lambda: Backend(ALEX))
    frame = np.full((720, 1280, 3), 80, np.uint8)
    monkeypatch.setattr(rt.automations, "_frame_source", lambda cam: (lambda: frame, lambda: None))
    with session_scope() as db:
        token = db.query(Automation).one().token
    r = ready.post(f"/api/hooks/{token}")  # no login, no CSRF token
    server.shutdown()
    assert r.json()["outcome"] == "matched" and r.json()["called"]
    assert got[0][0] == "/api/webhook/open-gate"
    assert json.loads(got[0][1]) == {"who": "Alex", "at": "Doorstep"}
    page = ready.get("/automations/1").text
    assert "Recognised: Alex" in page and "Its address was called" in page
    assert ready.get("/media/gate/1").headers["content-type"] == "image/jpeg"


def test_a_failed_call_is_shown(ready, monkeypatch):
    save(ready, actions=json.dumps([{"type": "webhook", "url": "http://127.0.0.1:9/x"}]))
    r = ready.post("/automations/1/call", data={"csrf_token": csrf(ready, "/users")})
    assert "The call failed" in r.text


def test_address_only_works_when_switched_on(ready, monkeypatch):
    save(ready, enabled=None)
    with session_scope() as db:
        token = db.query(Automation).one().token
    assert ready.post(f"/api/hooks/{token}").status_code == 409
    save(ready, id="1")
    monkeypatch.setattr(ready.app.state.runtime.automations, "run",
                        lambda aid, trigger, window=None: {"outcome": "no_face", "by": trigger})
    assert ready.get(f"/api/hooks/{token}").json() == {"outcome": "no_face", "by": "webhook"}
    assert ready.get(f"/api/hooks/gate/{token}").status_code == 200  # the old kind of address
    assert ready.post(f"/api/hooks/{token}?wait=false").status_code == 202
    ready.post("/automations/1/token", data={"csrf_token": csrf(ready, "/users")})
    assert ready.post(f"/api/hooks/{token}").status_code == 404


def test_delete_keeps_the_history(ready):
    save(ready)
    with session_scope() as db:
        db.add(GateCheck(automation_id=1, trigger="webhook", outcome="no_face"))
    ready.post("/automations/1/delete", data={"csrf_token": csrf(ready, "/users")})
    with session_scope() as db:
        assert db.query(Automation).count() == 0 and db.query(GateCheck).count() == 1
    assert ready.get("/automations/1", headers={"accept": "text/html"}).status_code == 404
