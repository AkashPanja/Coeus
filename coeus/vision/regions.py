"""Looking inside a region of the picture.

Region corners are saved as fractions of the picture as the camera sends it. A camera mounted
sideways is turned upright only for the detectors, so turning it later doesn't move a region.
"""
from __future__ import annotations

from dataclasses import dataclass

import cv2
import numpy as np

from coeus.vision.faces import DetectedFace
from coeus.vision.motion import ZoneSpec, zone_bbox

_TURNS = {90: cv2.ROTATE_90_CLOCKWISE, 180: cv2.ROTATE_180, 270: cv2.ROTATE_90_COUNTERCLOCKWISE}
MIN_SIDE = 640  # smaller cut-outs are enlarged, because the detectors miss tiny faces


def upright(image: np.ndarray, turn: int) -> np.ndarray:
    return cv2.rotate(image, _TURNS[turn]) if turn in _TURNS else image


def _box_back(box, turn: int, w: int, h: int) -> tuple[int, int, int, int]:
    """A box in the upright picture, moved back to the picture as sent (which is w x h)."""
    x, y, bw, bh = box
    if turn == 90:
        return y, h - x - bw, bh, bw
    if turn == 180:
        return w - x - bw, h - y - bh, bw, bh
    if turn == 270:
        return w - y - bh, x, bh, bw
    return x, y, bw, bh


def inside(point: tuple[float, float], region: ZoneSpec | None, ignore: list[ZoneSpec],
           shape: tuple[int, int]) -> bool:
    """Is this pixel in the region, and in none of the ignored ones?"""
    h, w = shape

    def within(z: ZoneSpec) -> bool:
        pts = np.array([[x * w, y * h] for x, y in z.points], np.float32)
        return len(pts) >= 3 and cv2.pointPolygonTest(pts, (float(point[0]), float(point[1])),
                                                      False) >= 0
    if region is not None and region.name != "full" and not within(region):
        return False
    return not any(within(z) for z in ignore)


@dataclass
class View:
    """The upright, possibly enlarged cut-out of a region, and the way back."""
    image: np.ndarray
    x: int
    y: int
    w: int
    h: int
    scale: float
    turn: int

    def back(self, box) -> tuple[int, int, int, int]:
        """A box found in `image`, in pixels of the whole picture."""
        x, y, w, h = _box_back([v / self.scale for v in box], self.turn, self.w, self.h)
        return round(x + self.x), round(y + self.y), round(w), round(h)


def view_of(frame: np.ndarray, region: ZoneSpec | None, turn: int = 0) -> View | None:
    x, y, w, h = zone_bbox(frame.shape[:2], region or ZoneSpec("full", []))
    cut = frame[y:y + h, x:x + w]
    if cut.size == 0:
        return None
    image, scale = upright(cut, turn), 1.0
    if min(image.shape[:2]) < MIN_SIDE:
        scale = min(3.0, MIN_SIDE / min(image.shape[:2]))
        image = cv2.resize(image, None, fx=scale, fy=scale, interpolation=cv2.INTER_CUBIC)
    return View(image, x, y, w, h, scale, turn)


def faces_in(backend, frame: np.ndarray, region: ZoneSpec | None, ignore: list[ZoneSpec],
             turn: int = 0) -> tuple[View | None, list[tuple[DetectedFace, tuple]]]:
    """Faces whose middle is inside the region, biggest first: (face in the view, box in the
    whole picture)."""
    view = view_of(frame, region, turn)
    if view is None:
        return None, []
    found = []
    for face in backend.detect(view.image):
        x, y, w, h = view.back(face.bbox)
        if inside((x + w / 2, y + h / 2), region, ignore, frame.shape[:2]):
            found.append((face, (x, y, w, h)))
    found.sort(key=lambda f: f[1][2] * f[1][3], reverse=True)
    return view, found


def person_in(detector, frame: np.ndarray, region: ZoneSpec | None, ignore: list[ZoneSpec],
              turn: int = 0):
    """The surest person standing in the region: feet or middle inside it. None if nobody."""
    view = view_of(frame, region, turn)
    if view is None:
        return None
    best = None
    for person in detector.detect(view.image):
        x, y, w, h = person.bbox
        feet = view.back((x + w / 2, y + h * .95, 0, 0))[:2]
        middle = view.back((x + w / 2, y + h / 2, 0, 0))[:2]
        if any(inside(p, region, ignore, frame.shape[:2]) for p in (feet, middle)) and \
                (best is None or person.score > best[0]):
            best = (person.score, view.back(person.bbox))
    return best


def mark(frame: np.ndarray, region: ZoneSpec | None, box=None) -> np.ndarray:
    """A copy of the picture with the region and the face drawn on it, for the run's record."""
    out, h, w = frame.copy(), *frame.shape[:2]
    line = max(2, round(w / 640))
    if region is not None and len(region.points) >= 3:
        pts = np.array([[x * (w - 1), y * (h - 1)] for x, y in region.points], np.int32)
        cv2.polylines(out, [pts], True, (63, 210, 255), line, cv2.LINE_AA)
    if box:
        x, y, bw, bh = (int(v) for v in box)
        cv2.rectangle(out, (x, y), (x + bw, y + bh), (255, 255, 255), line)
    return out
