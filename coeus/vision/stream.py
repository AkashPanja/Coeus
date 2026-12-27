"""One picture from a stream, and in plain words why there is none."""
from __future__ import annotations

import re
import subprocess
from dataclasses import dataclass


@dataclass(frozen=True)
class Look:
    jpeg: bytes | None
    problem: str = ""  # for the user
    said: str = ""  # what ffmpeg wrote
    fps: float = 0.0


WHY = [
    (r"401|403|unauthorized|forbidden", "The camera refused the login for this stream."),
    (r"404|not found|454|session not found", "The camera has no stream at this address."),
    (r"connection refused", "The camera is there, but nothing answers on this port."),
    (r"timed out|no route|unreachable", "Nothing answers at this address."),
    (r"resolve|name or service|nodename", "There is no device with this name in your network."),
    (r"invalid data|could not find codec|no streams|does not contain any stream",
     "Something answers there, but it isn't a video stream."),
]


def look(source: str, ffmpeg: str) -> Look:
    """A picture from a stream or a recorded file, giving up after a few seconds."""
    cmd = [ffmpeg, "-nostdin", "-hide_banner", "-v", "info"]
    if source.startswith("rtsp"):
        cmd += ["-rtsp_transport", "tcp", "-timeout", "6000000",
                "-analyzeduration", "1000000", "-probesize", "1000000"]
    cmd += ["-i", source, "-frames:v", "1", "-q:v", "2", "-f", "image2", "-c:v", "mjpeg", "-"]
    try:
        done = subprocess.run(cmd, capture_output=True, timeout=15)
        jpeg, said = done.stdout, done.stderr.decode(errors="replace")
    except subprocess.TimeoutExpired as err:
        jpeg, said = b"", (err.stderr or b"").decode(errors="replace") + "\n(gave up after 15 s)"
    except OSError as err:
        jpeg, said = b"", f"ffmpeg can't run: {err}"
    said = said.strip()[-2500:]
    if jpeg:
        fps = re.search(r"([\d.]+) fps", said)
        return Look(jpeg, said=said, fps=float(fps.group(1)) if fps else 0.0)
    return Look(None, next((text for pattern, text in WHY if re.search(pattern, said, re.I)),
                           "No picture came from this stream."), said)
