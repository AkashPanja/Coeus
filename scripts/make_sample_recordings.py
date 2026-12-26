#!/usr/bin/env python3
"""Make a pretend Surveillance Station share, to try Coeus without a NAS or cameras.

    python scripts/make_sample_recordings.py ./sample-volume [--days 2]

Creates <dir>/surveillance/<Camera>/<YYYYMMDD>AM|PM/<Camera>-<date>-<time>-<epoch_ms>-7.mp4
with short, drawn clips (needs ffmpeg), plus folders that aren't cameras, so the folder picker
has something to work out. Every picture is generated; nothing here was ever filmed.

The Garage camera is "mounted sideways": in Coeus, set its picture to "Turn right".
"""
from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import cv2
import numpy as np

FPS, SECONDS = 12, 20
AA = cv2.LINE_AA


# --- drawing ------------------------------------------------------------------------

def sky(w, h, top, bottom):
    t = np.linspace(0, 1, h)[:, None, None] ** .8
    return np.broadcast_to(np.array(top) * (1 - t) + np.array(bottom) * t, (h, w, 3)).copy()


def poly(img, pts, color):
    cv2.fillPoly(img, [np.array(pts, np.int32)], color, AA)


def glow(img, at, radius, color, power=.9):
    h, w = img.shape[:2]
    y, x = np.ogrid[:h, :w]
    fall = np.exp(-((x - at[0]) ** 2 + (y - at[1]) ** 2) / (2 * (radius / 2) ** 2))[..., None]
    img += fall * np.array(color, float) * power


def tree(img, x, base, size, color, sway=0.0):
    cv2.line(img, (int(x), int(base)), (int(x + sway), int(base - size)), (28, 36, 44),
             max(2, int(size / 14)), AA)
    rng = np.random.default_rng(int(x) + 100)
    for _ in range(26):
        dx, dy = rng.normal(0, size * .22), rng.normal(0, size * .20)
        shade = rng.uniform(.72, 1.15)
        cv2.circle(img, (int(x + dx + sway), int(base - size * 1.1 + dy)),
                   int(size * rng.uniform(.10, .2)), [c * shade for c in color], -1, AA)


def person(img, x, y, size, step, coat, skin=(120, 150, 190)):
    """A walking figure with its feet at x, y."""
    s, swing = size, np.sin(step) * size * .11
    cv2.ellipse(img, (int(x), int(y)), (int(s * .22), int(s * .05)), 0, 0, 360, (18, 20, 22), -1, AA)
    for k in (swing, -swing):
        cv2.line(img, (int(x), int(y - s * .45)), (int(x + k), int(y)), (46, 38, 34),
                 max(2, int(s * .09)), AA)
        cv2.line(img, (int(x), int(y - s * .76)), (int(x - k * 1.2), int(y - s * .42)),
                 [c * .8 for c in coat], max(2, int(s * .07)), AA)
    poly(img, [(x - s * .12, y - s * .82), (x + s * .12, y - s * .82), (x + s * .1, y - s * .42),
               (x - s * .1, y - s * .42)], coat)
    cv2.circle(img, (int(x), int(y - s * .92)), int(s * .085), skin, -1, AA)
    cv2.ellipse(img, (int(x), int(y - s * .955)), (int(s * .09), int(s * .06)), 0, 180, 360,
                (30, 28, 30), -1, AA)


def car(img, x, y, size, color, lights=True, back=1):
    s = size
    cv2.ellipse(img, (int(x), int(y)), (int(s * .56), int(s * .07)), 0, 0, 360, (14, 15, 17), -1, AA)
    poly(img, [(x - s * .5, y - s * .05), (x - s * .5, y - s * .2), (x - s * .3, y - s * .23),
               (x - s * .18, y - s * .38), (x + s * .2, y - s * .38), (x + s * .36, y - s * .22),
               (x + s * .5, y - s * .18), (x + s * .5, y - s * .05)], color)
    poly(img, [(x - s * .25, y - s * .23), (x - s * .16, y - s * .35), (x + s * .17, y - s * .35),
               (x + s * .29, y - s * .23)], (58, 50, 44))
    for wx in (-.3, .3):
        cv2.circle(img, (int(x + s * wx), int(y - s * .05)), int(s * .085), (20, 20, 22), -1, AA)
        cv2.circle(img, (int(x + s * wx), int(y - s * .05)), int(s * .04), (110, 110, 112), -1, AA)
    if lights:
        glow(img, (x + s * .5 * back, y - s * .15), s * .5, (150, 215, 255), .55)


def front_door(t, night):
    img = sky(960, 540, (54, 44, 38), (74, 66, 62)) if night else sky(960, 540, (150, 148, 140), (176, 180, 178))
    dim = .55 if night else 1
    poly(img, [(0, 0), (960, 0), (960, 210), (0, 210)], [c * dim for c in (118, 138, 156)])
    for y in range(18, 210, 22):  # bricks
        cv2.line(img, (0, y), (960, y), [c * dim for c in (100, 118, 136)], 1, AA)
    poly(img, [(0, 210), (960, 210), (960, 540), (0, 540)], [c * dim for c in (96, 122, 92)])
    poly(img, [(390, 210), (570, 210), (760, 540), (200, 540)], [c * dim for c in (150, 158, 164)])
    for i in range(7):
        y = 210 + 330 * (i / 7) ** 1.6
        cv2.line(img, (int(390 - 190 * (y - 210) / 330), int(y)), (int(570 + 190 * (y - 210) / 330), int(y)),
                 [c * dim for c in (122, 130, 136)], 2, AA)
    poly(img, [(420, 28), (540, 28), (540, 212), (420, 212)], [c * dim for c in (74, 60, 44)])
    poly(img, [(432, 40), (528, 40), (528, 204), (432, 204)], [c * dim for c in (96, 74, 46)])
    cv2.circle(img, (516, 128), 5, (90, 190, 220), -1, AA)
    for x in (372, 588):
        poly(img, [(x - 26, 200), (x + 26, 200), (x + 20, 246), (x - 20, 246)], [c * dim for c in (66, 92, 142)])
        tree(img, x, 204, 52, [c * dim for c in (70, 128, 74)], np.sin(t * 1.3 + x) * 1.5)
    k = (t % 18) / 14
    if k < 1:
        y = 520 - 270 * k
        person(img, 480 + 26 * np.sin(k * 3), y, 250 * (y / 540) ** 1.15, t * 6, (104, 66, 48))
    if night:
        glow(img, (480, 14), 420, (70, 150, 215), .8)
    return img


def street(t, night):
    img = sky(960, 540, (46, 32, 24), (92, 66, 56)) if night else sky(960, 540, (196, 170, 138), (214, 206, 196))
    dim = .42 if night else 1
    for i, (x, w, top) in enumerate([(0, 190, 96), (190, 150, 140), (340, 210, 70), (550, 160, 128), (710, 250, 88)]):
        poly(img, [(x, top), (x + w, top), (x + w, 300), (x, 300)], [c * dim * (.86 + .1 * (i % 3)) for c in (150, 152, 158)])
        for wy in range(top + 20, 270, 38):
            for wx in range(x + 18, x + w - 20, 40):
                lit = night and (wx * 7 + wy * 3) % 5 < 2
                cv2.rectangle(img, (wx, wy), (wx + 18, wy + 22), (110, 190, 235) if lit else [c * dim for c in (110, 100, 92)], -1)
    poly(img, [(0, 300), (960, 300), (960, 540), (0, 540)], [c * dim for c in (104, 102, 100)])
    poly(img, [(0, 300), (960, 300), (960, 330), (0, 330)], [c * dim for c in (156, 158, 160)])
    for x in range(-60, 960, 130):
        poly(img, [(x, 424), (x + 64, 424), (x + 60, 431), (x - 4, 431)], [c * max(dim, .6) for c in (200, 206, 208)])
    for x in (150, 470, 800):
        cv2.line(img, (x, 322), (x, 120), (60, 58, 56), 6, AA)
        cv2.line(img, (x, 122), (x + 40, 116), (60, 58, 56), 5, AA)
        if night:
            glow(img, (x + 40, 122), 260, (80, 160, 225), .55)
    car(img, (t * 150) % 1300 - 170, 402, 210, [c * max(dim, .7) for c in (70, 62, 168)], night)
    car(img, 1130 - (t * 118 + 400) % 1400, 498, 260, [c * max(dim, .7) for c in (150, 128, 92)], night, -1)
    person(img, 60 + (t * 26) % 860, 330, 84, t * 6, (70, 130, 160))
    return img


def back_garden(t, night):
    img = sky(960, 540, (60, 40, 28), (110, 74, 58)) if night else sky(960, 540, (222, 186, 146), (226, 214, 198))
    dim = .45 if night else 1
    for x in range(-20, 1000, 92):
        tree(img, x, 236, 118 + (x * 13) % 46, [c * dim for c in (72, 118, 74)], np.sin(t * .9 + x) * 4)
    for x in range(0, 960, 24):
        poly(img, [(x, 176), (x + 11, 166), (x + 22, 176), (x + 22, 262), (x, 262)], [c * dim * (.9 + .1 * ((x // 24) % 2)) for c in (104, 134, 160)])
    poly(img, [(0, 258), (960, 258), (960, 540), (0, 540)], [c * dim for c in (84, 146, 104)])
    for i in range(6):
        y0, y1 = 258 + 282 * (i / 6) ** 1.5, 258 + 282 * ((i + .5) / 6) ** 1.5
        poly(img, [(0, y0), (960, y0), (960, y1), (0, y1)], [c * dim for c in (92, 158, 114)])
    poly(img, [(610, 540), (960, 540), (960, 380), (720, 330)], [c * dim for c in (150, 162, 170)])
    poly(img, [(80, 300), (240, 300), (250, 318), (70, 318)], [c * dim for c in (92, 120, 150)])
    for x in (92, 226):
        cv2.line(img, (x, 318), (x, 356), [c * dim for c in (70, 92, 120)], 7, AA)
    x = 500 + 190 * np.sin(t * .8)
    cv2.circle(img, (int(x), int(430 - abs(np.sin(t * 3)) * 40)), 15, [c * max(dim, .7) for c in (70, 170, 235)], -1, AA)
    if night:
        glow(img, (840, 300), 340, (90, 165, 225), .7)
    return img


def garage(t, night):
    """Drawn upright, 540 wide and 960 high."""
    img = sky(540, 960, (52, 40, 34), (72, 62, 58)) if night else sky(540, 960, (190, 170, 146), (206, 200, 190))
    dim = .5 if night else 1
    poly(img, [(0, 120), (540, 120), (540, 430), (0, 430)], [c * dim for c in (168, 176, 182)])
    poly(img, [(-10, 128), (270, 40), (550, 128)], [c * dim for c in (70, 74, 112)])
    poly(img, [(80, 190), (460, 190), (460, 430), (80, 430)], [c * dim for c in (204, 206, 206)])
    for y in range(190, 430, 48):
        cv2.line(img, (80, y), (460, y), [c * dim for c in (168, 172, 174)], 3, AA)
    poly(img, [(0, 430), (540, 430), (540, 960), (0, 960)], [c * dim for c in (92, 132, 96)])
    poly(img, [(70, 430), (470, 430), (560, 960), (-20, 960)], [c * dim for c in (140, 142, 144)])
    car(img, 270, 640, 330, [c * max(dim, .65) for c in (96, 110, 84)], False)
    k = (t % 20) / 16
    if k < 1:
        person(img, 470 - 380 * k, 850 - 40 * np.sin(k * 3), 210, t * 6, (60, 90, 172))
    if night:
        glow(img, (270, 150), 420, (80, 160, 220), .75)
    return img


CAMERAS = {"Front Door": front_door, "Street": street, "Back Garden": back_garden, "Garage": garage}


def frames(scene, start: float, night: bool, seconds: int = SECONDS):
    rng = np.random.default_rng(7)
    grain = [rng.normal(0, 3.2 if night else 1.8, (540, 960, 1)) for _ in range(5)]
    y, x = np.ogrid[:540, :960]
    shade = (1 - .32 * (((x - 480) / 560) ** 2 + ((y - 270) / 330) ** 2))[..., None].clip(.45, 1)
    for n in range(int(seconds * FPS)):
        img = scene(start + n / FPS, night)
        if scene is garage:  # this camera hangs on its side
            img = np.rot90(img, 1)
        yield (img * shade + grain[n % 5]).clip(0, 255).astype(np.uint8)


def encode(scene, start, night, out: Path, seconds: int = SECONDS, size: str = "960x540"):
    out.parent.mkdir(parents=True, exist_ok=True)
    p = subprocess.Popen(["ffmpeg", "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "bgr24",
                          "-s", "960x540", "-r", str(FPS), "-i", "-", "-vf", f"gblur=.6,scale={size.replace('x', ':')}",
                          "-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", "veryfast", "-crf", "28",
                          "-g", str(FPS), "-movflags", "+faststart", str(out)], stdin=subprocess.PIPE)
    for f in frames(scene, start, night, seconds):
        p.stdin.write(f.tobytes())
    p.stdin.close()
    if p.wait():
        raise RuntimeError("ffmpeg failed")


# --- the share ------------------------------------------------------------------------

def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("folder")
    ap.add_argument("--days", type=int, default=2, help="days to fill, up to today")
    ap.add_argument("--timezone", default=os.environ.get("TZ") or "UTC")
    args = ap.parse_args()
    if shutil.which("ffmpeg") is None:
        print("ffmpeg is required (apt install ffmpeg / brew install ffmpeg / winget install ffmpeg)")
        return 1
    tz, vol = ZoneInfo(args.timezone), Path(args.folder).resolve()
    share = vol / "surveillance"
    for extra in (share / "@DetectionEvent", vol / "docker", vol / "photo"):
        extra.mkdir(parents=True, exist_ok=True)
    now = datetime.now(tz)
    made = share / "@samples"
    made.mkdir(exist_ok=True)
    for cam, scene in CAMERAS.items():
        # Four drawn clips per camera, used again and again across the days.
        clips = {}
        for night in (False, True):
            for part in range(2):
                clips[night, part] = made / f"{cam}-{int(night)}-{part}.mp4"
                if not clips[night, part].exists():
                    encode(scene, part * SECONDS, night, clips[night, part])
        rng = np.random.default_rng(len(cam))
        at = (now - timedelta(days=args.days - 1)).replace(hour=0, minute=0, second=0, microsecond=0)
        n = 0
        while at < now - timedelta(minutes=8):
            # Motion recordings: runs of clips back to back, then a quiet spell.
            for _ in range(int(rng.integers(3, 30))):
                night = not 6 <= at.hour < 18
                half = f"{at:%Y%m%d}{'AM' if at.hour < 12 else 'PM'}"
                out = share / cam / half / (f"{cam}-{at:%Y%m%d}-{at:%H%M%S}-"
                                            f"{int(at.timestamp() * 1000)}-7.mp4")
                out.parent.mkdir(parents=True, exist_ok=True)
                if not out.exists() and at < now - timedelta(minutes=8):
                    os.link(clips[night, n % 2], out)
                n += 1
                at += timedelta(seconds=SECONDS)
            at += timedelta(seconds=int(rng.exponential(420)))
        (share / cam / "cam_settings.conf").write_text("sample\n")
    old = time.time() - 3600  # look finished, not still recording
    for f in made.glob("*.mp4"):
        os.utime(f, (old, old))
    print(f"Sample share ready: {share}\nPoint COEUS_RECORDINGS_DIR (or RECORDINGS_PATH) at: {vol}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
