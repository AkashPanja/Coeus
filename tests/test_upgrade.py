"""A database from the first version opens in this one with nothing lost."""
import sqlite3
from pathlib import Path

import pytest
from sqlalchemy import select

from coeus import settings_store as ss
from coeus.models import (ArchiveJob, Automation, Camera, Event, FaceSample, GateCheck, Person,
                          Rule, User, YouTubeAccount, Zone)

OLD = Path(__file__).parent / "fixtures" / "first_version.sql"
TABLES = ["users", "cameras", "zones", "persons", "face_samples", "rules", "events",
          "archive_jobs", "gate_checks", "youtube_accounts"]


@pytest.fixture()
def upgraded(tmp_path, monkeypatch):
    """The app started twice on an old database: the second start must change nothing."""
    con = sqlite3.connect(tmp_path / "coeus.db")
    con.executescript(OLD.read_text())
    before = {t: con.execute(f"SELECT * FROM {t}").fetchall() for t in TABLES}
    names = {t: [c[1] for c in con.execute(f"PRAGMA table_info({t})")] for t in TABLES}
    con.close()
    for key, value in {"DATA_DIR": tmp_path, "RECORDINGS_DIR": tmp_path / "recs",
                       "SECRET_KEY": "new", "TIMEZONE": "UTC"}.items():
        monkeypatch.setenv(f"COEUS_{key}", str(value))
    monkeypatch.delenv("COEUS_ADMIN_PASSWORD", raising=False)
    (tmp_path / "recs").mkdir()
    from coeus.config import get_settings
    get_settings.cache_clear()
    from fastapi.testclient import TestClient

    from coeus.main import create_app
    with TestClient(create_app()):
        pass
    with TestClient(create_app(), follow_redirects=False) as client:
        yield client, before, names, tmp_path / "coeus.db"
    get_settings.cache_clear()


def test_every_old_row_and_value_survives(upgraded):
    _, before, names, path = upgraded
    con = sqlite3.connect(path)
    for table, rows in before.items():
        assert rows, table
        columns = ", ".join(names[table])
        assert con.execute(f"SELECT {columns} FROM {table}").fetchall() == rows, table
    con.close()


def test_the_old_gate_becomes_an_automation_with_its_address(upgraded):
    from coeus.db import session_scope
    client, *_ = upgraded
    with session_scope() as db:
        only, = db.scalars(select(Automation)).all()
        alex = db.scalar(select(Person).where(Person.name == "Alex"))
        assert (only.enabled, only.trigger, only.token) == (True, "webhook", "old-gate-token-000000")
        assert only.person_ids == [alex.id] and not only.everyone
        assert only.window_s == 12 and only.cooldown_s == 20
        assert only.action["url"].endswith("/api/webhook/gate")
        assert db.get(Camera, only.camera_id).name == "Front Door"
        assert db.scalar(select(GateCheck)).person_name == "Alex"
    assert client.get("/api/hooks/gate/some-other-token").status_code == 404


def test_old_logins_and_settings_still_work(upgraded):
    import re

    from coeus.db import session_scope
    client, *_ = upgraded
    assert client.get("/").headers["location"].startswith("/login")     # not the first-run page
    token = re.search(r'name="csrf_token" value="([^"]+)"', client.get("/login").text)[1]
    r = client.post("/login", data={"username": "admin", "password": "old-admin-pass",
                                    "csrf_token": token})
    assert r.status_code == 303 and client.get("/").status_code == 200
    for page in ["/events", "/automations", "/automations/1", "/persons", "/persons/1", "/cameras",
                 "/cameras/1/edit", "/recordings", "/jobs", "/youtube", "/settings", "/users",
                 "/rules/1/edit", "/system", "/api/cameras/1/regions"]:
        assert client.get(page).status_code == 200, page
    with session_scope() as db:
        assert db.scalar(select(User).where(User.username == "viewer")).all_cameras
        name, chosen = ss.llm_choice({k: ss.get(db, k) for k in ss.DEFAULTS})
        assert name in ("openai", "custom") and "sample-key" in chosen.values()
        assert ss.get(db, "archive.schedule_time") == "02:15"
        assert ss.get(db, "library.root") == "surveillance"
        assert db.scalar(select(YouTubeAccount)).credentials["refresh_token"] == "r"
        assert [z.name for z in db.scalars(select(Zone).order_by(Zone.id))] == ["Doorstep", "Tree"]
        assert len(db.scalar(select(FaceSample)).embedding) == 512
        assert db.scalar(select(Rule)).zone_names == ["Doorstep"]
        assert db.scalar(select(Event)).person_name == "Alex"
        assert {j.status for j in db.scalars(select(ArchiveJob))} == {"done", "failed"}
        assert not any(c.yt_public for c in db.scalars(select(Camera)))  # nothing goes public
