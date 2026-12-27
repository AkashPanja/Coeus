"""Run inside a built image: are ffmpeg and the face and person models there, do they load, and
does this ffmpeg join recordings with the G.711 sound that most cameras send?

    docker run --rm -i coeus:latest python - < scripts/check_image.py
"""
import hashlib
import subprocess
import sys
import tempfile
from pathlib import Path

import cv2

MODELS = {
    "face_detection_yunet_2023mar.onnx": "8f2383e4dd3cfbb4553ea8718107fc0423210dc964f9f4280604804ed2552fa4",
    "face_recognition_sface_2021dec.onnx": "0ba9fbfa01b5270c96627c4ef784da859931e02f04419c829e83484087c34e79",
    "object_detection_nanodet_2022nov.onnx": "4b82da9944b88577175ee23a459dce2e26e6e4be573def65b1055dc2d9720186",
}

failed = False
for name, expected in MODELS.items():
    path = Path("/app/models") / name
    if not path.exists():
        print("MISSING", name)
        failed = True
    elif hashlib.sha256(path.read_bytes()).hexdigest() != expected:
        print("DAMAGED", name)
        failed = True
    else:
        cv2.dnn.readNet(str(path))
        print("ok", name)
for tool in ("ffmpeg", "ffprobe"):
    print("ok", subprocess.run([tool, "-version"], check=True, capture_output=True, text=True).stdout.splitlines()[0])

sys.path.insert(0, "/app")
from coeus.recordings import merge  # noqa: E402

with tempfile.TemporaryDirectory() as tmp:
    for video in ("libx264", "libx265"):
        clips = []
        for i, sound in enumerate(("pcm_alaw", None, "pcm_mulaw")):
            clip = Path(tmp) / f"{video}{i}.mp4"
            cmd = ["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc=s=160x120:r=10:d=2"]
            if sound:
                cmd += ["-f", "lavfi", "-i", "sine=sample_rate=8000:duration=2", "-c:a", sound]
            subprocess.run([*cmd, "-c:v", video, "-pix_fmt", "yuv420p", "-f", "mov", str(clip)],
                           check=True, stderr=subprocess.DEVNULL)
            clips.append(merge.PlannedSegment(str(clip), f"2025-05-16T01:00:0{2 * i}", 2))
        notes = []
        out = merge.merge(clips, Path(tmp) / "out" / f"{video}.mp4", notes=notes)
        sound, seconds = merge.probe_sound(out), merge.probe_duration(out)
        good = sound and sound.codec == "aac" and abs(seconds - 6) < 0.3 and not notes
        print("ok" if good else "FAILED", "join with camera sound,", video, sound, seconds, notes)
        failed = failed or not good
sys.exit(failed)
