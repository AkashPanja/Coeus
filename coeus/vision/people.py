"""Finds people in a picture with NanoDet (OpenCV Zoo, Apache-2.0), on the CPU.

It runs only when something moves in a region an automation watches, so its cost is a short
burst rather than a constant load.
"""
from __future__ import annotations

import threading
from dataclasses import dataclass
from pathlib import Path

import cv2
import numpy as np

from coeus.vision.faces import ensure_model

SIZE = 416
STRIDES = (8, 16, 32)
BINS = 8  # each box side is predicted as a distribution over 0..7 strides
PERSON = 0  # COCO class
MEAN = np.array([103.53, 116.28, 123.675], np.float32)
STD = np.array([57.375, 57.12, 58.395], np.float32)


@dataclass
class DetectedPerson:
    bbox: tuple[int, int, int, int]  # x, y, w, h
    score: float


class PersonDetector:
    name = "nanodet"

    def __init__(self, models_dir: Path, min_score: float = 0.4):
        self.models_dir, self.min_score = models_dir, min_score
        self._lock = threading.Lock()
        self._net = None

    def _outputs(self, square: np.ndarray) -> list[np.ndarray]:
        blob = cv2.dnn.blobFromImage((square.astype(np.float32) - MEAN) / STD)
        with self._lock:
            if self._net is None:
                self._net = cv2.dnn.readNet(str(ensure_model(self.models_dir, "nanodet")))
            self._net.setInput(blob)
            outs = self._net.forward(self._net.getUnconnectedOutLayersNames())
        return [np.asarray(o).reshape(-1, np.asarray(o).shape[-1]) for o in outs]

    def detect(self, image: np.ndarray) -> list[DetectedPerson]:
        h, w = image.shape[:2]
        scale = SIZE / max(h, w)
        small = cv2.resize(image, (max(1, round(w * scale)), max(1, round(h * scale))),
                           interpolation=cv2.INTER_AREA if scale < 1 else cv2.INTER_LINEAR)
        square = np.zeros((SIZE, SIZE, 3), np.uint8)
        square[:small.shape[0], :small.shape[1]] = small
        # Outputs come in an order that depends on the OpenCV version: pair them by size.
        outs = self._outputs(square)
        scores = {len(o): o for o in outs if o.shape[1] == 80}
        sides = {len(o): o for o in outs if o.shape[1] == 4 * BINS}
        boxes, found = [], []
        for stride in STRIDES:
            n = SIZE // stride
            score, side = scores[n * n][:, PERSON], sides[n * n]
            keep = np.flatnonzero(score >= self.min_score)
            if not len(keep):
                continue
            dist = np.exp(side[keep].reshape(-1, BINS))
            dist = (dist / dist.sum(1, keepdims=True) @ np.arange(BINS)).reshape(-1, 4) * stride
            cx = (keep % n) * stride + (stride - 1) / 2
            cy = (keep // n) * stride + (stride - 1) / 2
            for x, y, (left, top, right, bottom), s in zip(cx, cy, dist, score[keep]):
                boxes.append([float(x - left), float(y - top), float(left + right),
                              float(top + bottom)])
                found.append(float(s))
        if not boxes:
            return []
        out = []
        for i in np.asarray(cv2.dnn.NMSBoxes(boxes, found, self.min_score, 0.6)).flatten():
            x, y, bw, bh = (v / scale for v in boxes[i])
            x0, y0 = max(0, int(x)), max(0, int(y))
            out.append(DetectedPerson((x0, y0, min(w, int(x + bw)) - x0,
                                       min(h, int(y + bh)) - y0), found[i]))
        return out
