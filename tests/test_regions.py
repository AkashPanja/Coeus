"""Saving regions, and what happens to the things that use them."""
from coeus.db import session_scope
from coeus.models import Automation, Camera, Rule, Zone
from tests.test_web import client, csrf, login  # noqa: F401  (client is a fixture)

BOX = [[.1, .1], [.5, .1], [.5, .6], [.1, .6]]


def save(client, regions, cam=1):  # noqa: F811
    return client.post(f"/api/cameras/{cam}/regions", json={"regions": regions},
                       headers={"X-CSRF-Token": csrf(client, "/users")})


def setup(client):  # noqa: F811
    login(client)
    with session_scope() as db:
        db.add_all([Camera(name="Front Door"), Camera(name="Street")])
    r = save(client, [{"id": None, "name": "Doorstep", "kind": "include", "points": BOX},
                      {"id": None, "name": "Trees", "kind": "exclude", "points": BOX}])
    assert r.status_code == 200, r.text
    return r.json()["regions"]


def test_regions_come_back_exactly_as_drawn(client):  # noqa: F811
    saved = setup(client)
    again = client.get("/api/cameras/1/regions").json()["regions"]
    assert again == saved and again[0]["points"] == BOX
    assert [r["kind"] for r in again] == ["include", "exclude"]
    cfg = client.app.state.runtime
    with session_scope() as db:
        cam = db.get(Camera, 1)
        cam.monitor_enabled, cam.sub_rtsp_url = True, "rtsp://x"
    zones = cfg.camera_configs()[0].zones  # what the motion detector is given
    assert zones[0].points == BOX and zones[0].name == "Doorstep"


def test_several_regions_and_clashing_names(client):  # noqa: F811
    saved = setup(client)
    more = saved + [{"id": None, "name": "doorstep", "points": BOX}, {"name": "", "points": BOX},
                    {"name": "full", "points": BOX}, {**saved[0], "name": "Copy"}]
    names = [r["name"] for r in save(client, more).json()["regions"]]
    assert len(set(n.lower() for n in names)) == 6 and "full" not in names


def test_rename_is_followed(client):  # noqa: F811
    saved = setup(client)
    with session_scope() as db:
        db.add(Automation(name="Bell", camera_id=1, region_id=saved[0]["id"], action={}))
        db.add_all([Rule(name="One", camera_ids=[1], zone_names=["Doorstep", "Trees"]),
                    Rule(name="Other camera", camera_ids=[2], zone_names=["Doorstep"]),
                    Rule(name="All", camera_ids=[], zone_names=["Doorstep"])])
    saved[0]["name"] = "Gate step"
    out = save(client, saved).json()["regions"]
    assert out[0]["id"] == saved[0]["id"] and out[0]["used_by"] == ["Bell", "One", "All"]
    with session_scope() as db:
        got = {r.name: r.zone_names for r in db.query(Rule)}
    assert got == {"One": ["Gate step", "Trees"], "Other camera": ["Doorstep"],
                   "All": ["Gate step"]}
    assert "Gate step" in client.get("/automations").text


def test_deleting_a_used_region_stops_the_automation(client):  # noqa: F811
    saved = setup(client)
    with session_scope() as db:
        db.add(Automation(name="Bell", token="tok", camera_id=1, region_id=saved[0]["id"],
                          everyone=True, action={"type": "webhook", "url": "http://x"}))
        db.add(Rule(name="Tell me", camera_ids=[1], zone_names=["Doorstep"]))
    assert save(client, saved[1:]).status_code == 200
    page = client.get("/automations").text
    assert "Its region was deleted" in page and "no region called Doorstep" in page
    r = client.post("/api/hooks/tok")
    assert r.status_code == 409 and r.json()["outcome"] == "disabled"


def test_bad_input_changes_nothing(client):  # noqa: F811
    setup(client)
    for bad in ([{"name": "Two", "points": BOX[:2]}], [{"name": "x", "points": [["a", 1]] * 3}],
                [{"name": "x", "points": BOX * 20}], "nonsense", None):
        r = save(client, bad)
        assert r.status_code == 400 and r.json()["detail"], bad
    assert len(client.get("/api/cameras/1/regions").json()["regions"]) == 2
    r = save(client, [{"name": "Out", "points": [[-1, 2], [.5, 0], [9, 9]]}])
    assert r.json()["regions"][0]["points"] == [[0, 1], [.5, 0], [1, 1]]


def test_names_cannot_break_out_of_the_page(client):  # noqa: F811
    saved = setup(client)
    saved[0]["name"] = "</script><script>alert(1)</script>"
    save(client, saved)
    for path in ("/automations/new", "/cameras/1/edit", "/cameras/1/regions", "/automations"):
        assert "<script>alert(1)" not in client.get(path).text, path


def test_picture_falls_back_to_a_recording(client, recordings):  # noqa: F811
    from datetime import datetime

    from tests.conftest import HAS_FFMPEG, make_segment
    setup(client)
    assert client.get("/api/cameras/1/picture.jpg").status_code == 404
    if HAS_FFMPEG:
        make_segment(recordings, "Street", datetime(2025, 5, 16, 12, 30, 0), seconds=2)
        with session_scope() as db:
            db.get(Camera, 2).recording_folder = "Street"
        r = client.get("/api/cameras/2/picture.jpg")
        assert r.status_code == 200 and r.content[:2] == b"\xff\xd8"


def test_only_admins(client):  # noqa: F811
    from tests.test_users import add_user, sign_in
    setup(client)
    add_user(client, "ravi")
    ravi = sign_in(client, "ravi")
    assert ravi.get("/api/cameras/1/regions").status_code == 403
    assert ravi.get("/api/cameras/1/picture.jpg").status_code == 403
    with session_scope() as db:
        assert db.query(Zone).count() == 2
