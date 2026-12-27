"""Run inside a built image: are ffmpeg and the face and person models there, and do they load?

    docker run --rm -i coeus:latest python - < scripts/check_image.py
"""
import hashlib
import subprocess
import sys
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
sys.exit(failed)
