"""Who may sign in, and what they may see."""
from fastapi.testclient import TestClient

from coeus.db import session_scope
from coeus.models import Camera, Event, User
from tests.test_web import client, csrf, login  # noqa: F401  (client is a fixture)


def add_user(client, name, password="password-1", **form):
    return client.post("/users", data={"csrf_token": csrf(client, "/users"), "username": name,
                                       "password": password, **form})


def sign_in(client, name, password="password-1"):
    c = TestClient(client.app)
    r = c.post("/login", data={"username": name, "password": password, "csrf_token": csrf(c)},
               follow_redirects=False)
    assert r.status_code == 303, r.text
    return c


def signed_in(c):
    return c.get("/events", follow_redirects=False).status_code == 200


def uid(name):
    with session_scope() as db:
        return db.query(User).filter(User.username == name).one().id


def test_deleted_users_cookie_never_fits_the_next_user(client):  # noqa: F811
    login(client)
    add_user(client, "ravi")
    ravi, ravi_id = sign_in(client, "ravi"), uid("ravi")
    client.post(f"/users/{ravi_id}/delete", data={"csrf_token": csrf(client, "/users")})
    assert not signed_in(ravi)
    add_user(client, "meera", role="admin")
    assert uid("meera") == ravi_id  # SQLite hands the id out again
    assert not signed_in(ravi)


def test_password_change_signs_out_other_devices(client):  # noqa: F811
    login(client)
    other = sign_in(client, "admin", "secret-pass")
    client.post("/users/password", data={"csrf_token": csrf(client, "/users"),
                                         "current": "secret-pass", "new": "new-pass-99"})
    assert signed_in(client) and not signed_in(other)


def test_new_users_are_viewers_unless_told_otherwise(client):  # noqa: F811
    login(client)
    add_user(client, "ravi")
    ravi = sign_in(client, "ravi")
    assert ravi.get("/cameras").status_code == 403
    client.post(f"/users/{uid('ravi')}/access", data={"csrf_token": csrf(client, "/users"),
                                                      "role": "admin"})
    assert ravi.get("/cameras").status_code == 200


def test_admin_cannot_demote_themselves(client):  # noqa: F811
    login(client)
    r = client.post(f"/users/{uid('admin')}/access", data={"csrf_token": csrf(client, "/users"),
                                                           "role": "viewer"})
    assert "change your own role" in r.text and client.get("/cameras").status_code == 200


def test_admin_resets_password_and_signs_out(client):  # noqa: F811
    login(client)
    add_user(client, "ravi")
    ravi = sign_in(client, "ravi")
    client.post(f"/users/{uid('ravi')}/password", data={"csrf_token": csrf(client, "/users"),
                                                        "password": "another-pass"})
    assert not signed_in(ravi)
    ravi = sign_in(client, "ravi", "another-pass")
    client.post(f"/users/{uid('ravi')}/sign-out", data={"csrf_token": csrf(client, "/users")})
    assert not signed_in(ravi)


def test_viewer_sees_only_their_cameras(client, tmp_path):  # noqa: F811
    login(client)
    pic = tmp_path / "e.jpg"
    pic.write_bytes(b"x")
    with session_scope() as db:
        db.add_all([Camera(name="Porch"), Camera(name="Study")])
        db.flush()
        db.add_all([Event(camera_id=1, camera_name="Porch", type="motion", snapshot_path=str(pic)),
                    Event(camera_id=2, camera_name="Study", type="motion", snapshot_path=str(pic))])
    add_user(client, "ravi", role="viewer", cameras="some", camera_ids="1")
    ravi = sign_in(client, "ravi")
    page = ravi.get("/events").text
    assert "Porch" in page and "Study" not in page
    assert ravi.get("/media/events/1/snapshot").status_code == 200
    assert ravi.get("/media/events/2/snapshot").status_code == 404
    assert ravi.get("/cameras/2/snapshot.jpg").status_code == 404
    assert ravi.get("/media/faces/1").status_code == 403
    with session_scope() as db:  # losing the last camera must not mean "all cameras"
        db.query(User).filter(User.username == "ravi").one().camera_ids = []
    assert "Porch" not in ravi.get("/events").text


def test_lockout_counts_the_username_across_addresses(client):  # noqa: F811
    from coeus.security import throttle
    for i in range(20):
        throttle.fail(f"10.0.0.{i}", "admin")
    assert "Too many failed attempts" in login(client).text


def test_secret_key_is_generated_once(settings):
    from coeus.security import persistent_secret
    path = settings.data_dir / "secret.key"
    key = persistent_secret(path)
    assert len(key) == 64 and persistent_secret(path) == key
    assert path.stat().st_mode & 0o077 == 0
