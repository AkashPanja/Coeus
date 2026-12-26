"""Records cameras that have no Surveillance Station: RTSP to 10-minute MP4 files.

The video is copied, not re-encoded, so it costs almost no processor time. Files are named
like Surveillance Station's, so backup, wall and timeline treat both the same.
"""
from __future__ import annotations

import logging
import os
import re
import subprocess
import threading
import time
from dataclasses import dataclass
from pathlib import Path

from coeus.config import Settings

log = logging.getLogger(__name__)
CLIP_SECONDS = 600


def folder_name(camera_name: str) -> str:
    """A safe folder name for a camera."""
    return re.sub(r"[^\w .()-]+", "_", camera_name).strip(" .") or "Camera"


@dataclass(frozen=True)
class RecordConfig:
    id: int
    folder: str
    url: str


def ffmpeg_command(ffmpeg: str, url: str, folder: Path, clip_seconds: int = CLIP_SECONDS
                   ) -> list[str]:
    name = folder.name.replace("%", "%%")
    cmd = [ffmpeg, "-nostdin", "-hide_banner", "-loglevel", "error"]
    if url.startswith("rtsp"):
        cmd += ["-rtsp_transport", "tcp", "-timeout", "15000000",
                "-analyzeduration", "1500000", "-probesize", "1500000"]
    return cmd + ["-i", url, "-map", "0:v:0", "-map", "0:a:0?", "-c:v", "copy", "-c:a", "aac",
                  "-f", "segment", "-segment_time", str(clip_seconds), "-segment_atclocktime", "1",
                  "-reset_timestamps", "1", "-segment_format", "mp4",
                  "-segment_format_options", "movflags=+faststart", "-strftime", "1",
                  str(folder.parent).replace("%", "%%") + f"/{name}/{name}-%Y%m%d-%H%M%S-%s-1.mp4"]


class Recorder(threading.Thread):
    def __init__(self, cfg: RecordConfig, settings: Settings):
        super().__init__(daemon=True, name=f"rec-{cfg.id}")
        self.cfg, self.settings = cfg, settings
        self.error = ""
        self.ok_since = 0.0
        self.down_since = time.time()
        self._halt = threading.Event()
        self._proc: subprocess.Popen | None = None

    def run(self) -> None:
        folder = self.settings.own_recordings_dir / self.cfg.folder
        folder.mkdir(parents=True, exist_ok=True)
        cmd = ffmpeg_command(self.settings.ffmpeg, self.cfg.url, folder)
        wait = 5
        while not self._halt.is_set():
            started = time.time()
            self._proc = subprocess.Popen(cmd, stderr=subprocess.PIPE, text=True,
                                          env={**os.environ, "TZ": self.settings.timezone})
            self.ok_since = started
            _, err = self._proc.communicate()
            if self._halt.is_set():
                break
            # The address can hold the camera's password: keep it out of messages and logs.
            self.error = (err or "the camera closed the connection").replace(
                self.cfg.url, "the camera").strip()[-300:]
            self.ok_since, self.down_since = 0.0, time.time()
            log.warning("recording of %s stopped: %s", self.cfg.folder, self.error)
            wait = 5 if time.time() - started > 60 else min(wait * 2, 300)
            self._halt.wait(wait)

    def stop(self) -> None:
        self._halt.set()
        proc = self._proc
        if proc and proc.poll() is None:
            proc.terminate()  # ffmpeg finishes the current file


class RecorderManager:
    def __init__(self, settings: Settings):
        self.settings = settings
        self.recorders: dict[int, Recorder] = {}
        self._lock = threading.Lock()

    def sync(self, configs: list[RecordConfig]) -> None:
        wanted = {c.id: c for c in configs}
        with self._lock:
            for cid in list(self.recorders):
                if wanted.get(cid) != self.recorders[cid].cfg:
                    self.recorders.pop(cid).stop()
            for cid, cfg in wanted.items():
                if cid not in self.recorders:
                    self.recorders[cid] = Recorder(cfg, self.settings)
                    self.recorders[cid].start()

    def stop_all(self) -> None:
        with self._lock:
            for rec in self.recorders.values():
                rec.stop()
            self.recorders.clear()


def delete_old(folder: Path, keep_days: int, backed_up, now: float | None = None) -> int:
    """Delete clips older than keep_days. `backed_up(day)` guards days still to be uploaded."""
    from coeus.recordings.synology import parse_segment_name
    now, n = now or time.time(), 0
    for path in folder.glob("*.mp4"):
        info = parse_segment_name(path.name)
        if info and now - info["utc_start"].timestamp() > keep_days * 86400 \
                and backed_up(info["local_start"].date()):
            path.unlink(missing_ok=True)
            n += 1
    return n
