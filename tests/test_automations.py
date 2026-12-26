import time
from types import SimpleNamespace

import numpy as np
import pytest

from coeus import settings_store as ss
from coeus.actions.engine import ActionResult
from coeus.automations import LatestFrame, carry_over_gate, decide
from coeus.llm.providers import Identification
from coeus.models import Automation, Camera, GateCheck, Person, Zone
from coeus.vision.faces import DetectedFace, Match, normalise
from coeus.vision.people import DetectedPerson
from coeus.vision.regions import view_of

ALEX = normalise(np.random.default_rng(1).normal(size=128).astype(np.float32))
STRANGER = normalise(np.random.default_rng(9).normal(size=128).astype(np.float32))


# --- decide(): pure decision table ------------------------------------------------

def m(pid, name, score=0.6):
    return Match(pid, name, score)


@pytest.mark.parametrize("method,allowed,local,llm,expect", [
    ("local", None, m(1, "Alex"), None, "matched"),
    ("local", {2}, m(1, "Alex"), None, "denied"),
    ("local", None, Match(None, "unknown", .1), None, None),
    ("llm", None, None, (1, "Alex", .9), "matched"),
    ("llm", None, None, (1, "Alex", .5), None),          # below min confidence
    ("local+llm", None, Match(None, "unknown", .1), (1, "Alex", .9), "matched"),
    ("local+llm", None, m(1, "Alex"), None, "matched"),   # no LLM needed
    ("both", None, m(1, "Alex"), (1, "Alex", .9), "matched"),
    ("both", None, m(1, "Alex"), (2, "Sam", .9), "no_match"),
    ("both", None, m(1, "Alex"), None, None),            # waits for the LLM
])
def test_decide(method, allowed, local, llm, expect):
    v = decide(method, allowed, local, llm, 0.75)
    assert (v.outcome if v else None) == expect


# --- Automations.run with fakes ----------------------------------------------------

class Backend:
    """Sees one face in the middle of whatever it is shown."""
    name = "fake"

    def __init__(self, emb):
        self.emb = emb

    def detect(self, img):
        h, w = img.shape[:2]
        return [] if self.emb is None else [DetectedFace((w // 2 - 45, h // 2 - 45, 90, 90), .9,
                                                         np.zeros(15))]

    def embed(self, img, face):
        return self.emb


class LLM:
    name, model = "fake", "fake"

    def __init__(self, name, conf):
        self.answer, self.calls = Identification(name, conf, "looks like them"), 0

    def identify(self, face, refs):
        self.calls += 1
        return self.answer


@pytest.fixture
def env(settings, db, monkeypatch):
    from coeus.services import Runtime
    db.add_all([Person(name="Alex"), Person(name="Sam"), Camera(name="Front Door")])
    db.commit()
    rt = Runtime(settings)
    rt.gallery.load([(1, "Alex", ALEX.tobytes())])
    ctl = rt.automations
    frame = np.full((720, 1280, 3), 80, np.uint8)
    monkeypatch.setattr("coeus.automations.INTERVAL", 0.01)
    monkeypatch.setattr(ctl, "_frame_source", lambda cam_id: (lambda: frame, lambda: None))
    called = []
    monkeypatch.setattr(ctl, "call", lambda plan, person, conf: called.append(person)
                        or ActionResult(True, "ok"))

    def run(emb, trigger="webhook", **cfg):
        monkeypatch.setattr(rt, "face_backend", lambda: Backend(emb))
        db.query(Automation).delete()
        row = Automation(**{**dict(name="Gate", token="t1", camera_id=1, everyone=True,
                                   window_s=0.3, cooldown_s=0, action={}), **cfg})
        db.add(row)
        db.commit()
        return ctl.run(row.id, trigger)
    return SimpleNamespace(rt=rt, ctl=ctl, called=called, run=run, db=db, frame=frame)


def test_known_person_starts_the_call_and_is_logged(env):
    res = env.run(ALEX)
    assert res["outcome"] == "matched" and res["called"] and res["person"] == "Alex"
    assert res["opened"]  # what the old gate webhook answered
    assert env.called == ["Alex"]
    row = env.db.query(GateCheck).one()
    assert row.trigger == "webhook" and row.source == "on-device" and row.snapshot_path


def test_not_allowed_stranger_and_nobody(env):
    assert env.run(ALEX, everyone=False, person_ids=[2])["outcome"] == "denied"
    assert env.run(ALEX, everyone=False, person_ids=[])["outcome"] == "denied"  # empty = nobody
    assert env.run(STRANGER)["outcome"] == "no_match"
    assert env.run(None)["outcome"] == "no_face"
    assert env.called == []


def test_only_faces_inside_the_region_count(env):
    env.db.add_all([Zone(id=1, camera_id=1, name="Corner",
                         points=[[0, 0], [.2, 0], [.2, .2], [0, .2]]),
                    Zone(id=2, camera_id=1, name="Doorstep",
                         points=[[.3, .3], [.7, .3], [.7, .7], [.3, .7]])])
    env.db.commit()
    assert env.run(ALEX, region_id=2)["outcome"] == "matched"
    # A triangle whose box is seen, but whose inside doesn't hold the face.
    env.db.add(Zone(id=3, camera_id=1, name="Edge", points=[[0, 0], [1, 0], [0, .3]]))
    env.db.commit()
    assert env.run(ALEX, region_id=3)["outcome"] == "no_face"


def test_ignored_regions_are_cut_out(env):
    env.db.add(Zone(id=1, camera_id=1, name="Poster", kind="exclude",
                    points=[[.4, .4], [.6, .4], [.6, .6], [.4, .6]]))
    env.db.commit()
    assert env.run(ALEX)["outcome"] == "no_face"


def test_deleted_region_stops_it_instead_of_looking_everywhere(env):
    assert env.run(ALEX, region_id=77)["outcome"] == "disabled"
    assert env.run(ALEX, region_gone=True)["outcome"] == "disabled"
    assert env.run(ALEX, enabled=False)["outcome"] == "disabled"
    assert env.run(ALEX, camera_id=None)["outcome"] == "disabled"
    assert env.called == []


def test_small_faces_are_explained(env, monkeypatch):
    class Tiny(Backend):
        def detect(self, img):
            return [DetectedFace((100, 100, 30, 34), .9, np.zeros(15))]
    monkeypatch.setattr(env.rt, "face_backend", lambda: Tiny(STRANGER))
    row = Automation(name="G", camera_id=1, everyone=True, window_s=.1, action={})
    env.db.add(row)
    env.db.commit()
    assert "30 pixels wide" in env.ctl.run(row.id, "manual")["detail"]


def test_llm_identifies_from_people_list(env, monkeypatch):
    llm = LLM("Sam", 0.88)
    monkeypatch.setattr(env.rt, "llm", lambda: llm)
    res = env.run(STRANGER, method="local+llm", max_llm_calls=2)
    assert (res["outcome"], res["person"], res["source"]) == ("matched", "Sam", "llm")
    assert res["confidence"] == 0.88 and llm.calls == 1


def test_llm_low_confidence_and_call_budget(env, monkeypatch):
    llm = LLM("Sam", 0.5)
    monkeypatch.setattr(env.rt, "llm", lambda: llm)
    assert env.run(None, method="llm", llm_image="frame", max_llm_calls=2)["outcome"] == "no_face"
    assert llm.calls == 2  # never more than the budget


def test_both_requires_agreement(env, monkeypatch):
    monkeypatch.setattr(env.rt, "llm", lambda: LLM("Sam", 0.95))
    res = env.run(ALEX, method="both", max_llm_calls=1)
    assert res["outcome"] == "no_match" and "the AI says Sam" in res["detail"]


def test_waits_after_a_match(env):
    res = env.run(ALEX, cooldown_s=60)
    row = env.db.query(Automation).one()
    assert res["outcome"] == "matched"
    assert env.ctl.run(row.id, "webhook")["outcome"] == "cooldown"


# --- A person walks in ---------------------------------------------------------------

def test_person_in_the_region_starts_a_run(env, monkeypatch):
    env.db.add(Zone(id=1, camera_id=1, name="Doorstep",
                    points=[[.3, .3], [.7, .3], [.7, .9], [.3, .9]]))
    env.db.add(Automation(id=5, name="Walk in", camera_id=1, region_id=1, trigger="person",
                          everyone=True, action={}))
    env.db.add(Automation(id=6, name="Bell only", camera_id=1, trigger="webhook", everyone=True,
                          action={}))
    env.db.commit()
    started, where = [], {"box": (0, 0, 60, 60)}
    monkeypatch.setattr(env.ctl, "run", lambda aid, trigger, window=None: started.append(aid))

    class People:
        def detect(self, img):
            h, w = img.shape[:2]
            return [DetectedPerson(tuple(where["box"]), .8)] if where["box"] else []
    monkeypatch.setattr(env.rt, "person_detector", lambda: People())

    def moves(regions):
        env.ctl._last_auto.clear()
        started.clear()
        env.ctl.on_activity(1, env.frame, regions)
        time.sleep(.1)
        return list(started)
    assert moves({"Doorstep"}) == []          # somebody, but in the padding outside the region
    where["box"] = (250, 150, 120, 200)
    assert moves({"Doorstep"}) == [5]
    assert moves({"Street"}) == []            # movement in another region
    where["box"] = None
    assert moves({"Doorstep"}) == []          # movement, but no person

    def broken():
        raise RuntimeError("no model")
    monkeypatch.setattr(env.rt, "person_detector", broken)
    assert moves({"Doorstep"}) == [5]         # without the person model, the face decides


def test_a_check_sees_the_newest_picture_not_the_buffer(monkeypatch):
    class Cap:
        n = 0

        def isOpened(self):
            return True

        def read(self):
            time.sleep(.002)
            Cap.n += 1
            return True, np.full((2, 2, 3), Cap.n % 250, np.uint8)

        def release(self):
            pass
    monkeypatch.setattr("coeus.automations.cv2.VideoCapture", lambda *a: Cap())
    src = LatestFrame("rtsp://x")
    time.sleep(.3)
    assert src()[0, 0, 0] > 40
    src.close()


# --- Sideways cameras ------------------------------------------------------------------

@pytest.mark.parametrize("turn", [0, 90, 180, 270])
def test_boxes_come_back_to_the_picture_as_sent(turn):
    frame = np.zeros((400, 700, 3), np.uint8)
    frame[300:340, 100:150] = 255
    view = view_of(frame, None, turn)
    ys, xs = np.nonzero(view.image[..., 0] > 128)
    box = (xs.min(), ys.min(), xs.max() - xs.min() + 1, ys.max() - ys.min() + 1)
    assert np.allclose(view.back(box), (100, 300, 50, 40), atol=2)


# --- The old single gate ------------------------------------------------------------------

def test_old_gate_becomes_an_automation_once(db):
    db.add(Camera(id=3, name="Front Door"))
    ss.set_(db, "gate", {"enabled": True, "camera_id": 3, "mode": "both", "person_ids": [],
                         "token": "old-token", "method": "local+llm", "cooldown_s": 45,
                         "action": {"type": "homeassistant", "service": "switch.turn_on"}})
    carry_over_gate(db)
    carry_over_gate(db)
    a = db.query(Automation).one()
    assert (a.token, a.trigger, a.camera_id, a.everyone, a.cooldown_s) == (
        "old-token", "both", 3, True, 45)
    assert a.region_id is None and not a.region_gone  # it looked at the whole picture
    assert a.action["service"] == "switch.turn_on" and a.enabled


def test_unused_gate_leaves_nothing(db):
    ss.set_(db, "gate", {"token": "made-by-opening-the-page"})
    carry_over_gate(db)
    assert db.query(Automation).count() == 0
