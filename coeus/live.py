"""Live view: a camera's stream repackaged for the browser (HLS), without decoding it.

One small ffmpeg copy runs per camera, only while someone is watching.
"""
from __future__ import annotations

import logging
import shutil
import subprocess
import threading
import time
from pathlib import Path

log = logging.getLogger(__name__)
IDLE_SECONDS = 25


class LiveStream:
    def __init__(self, url: str, folder: Path, ffmpeg: str):
        self.url, self.folder = url, folder
        self.last_seen = time.monotonic()
        shutil.rmtree(folder, ignore_errors=True)
        folder.mkdir(parents=True)
        cmd = [ffmpeg, "-nostdin", "-hide_banner", "-loglevel", "error"]
        if url.startswith("rtsp"):
            cmd += ["-rtsp_transport", "tcp", "-timeout", "10000000",
                "-analyzeduration", "1500000", "-probesize", "1500000"]
        cmd += ["-i", url, "-map", "0:v:0", "-map", "0:a:0?", "-c:v", "copy", "-c:a", "aac",
                "-f", "hls", "-hls_time", "1", "-hls_list_size", "8",
                "-hls_flags", "delete_segments+omit_endlist+independent_segments",
                "-hls_segment_filename", str(folder / "s%05d.ts"), str(folder / "live.m3u8")]
        self.proc = subprocess.Popen(cmd, stderr=subprocess.DEVNULL)

    def stop(self) -> None:
        if self.proc.poll() is None:
            self.proc.kill()
            self.proc.wait(5)
        shutil.rmtree(self.folder, ignore_errors=True)


class LiveManager:
    def __init__(self, base: Path, ffmpeg: str):
        self.base, self.ffmpeg = base, ffmpeg
        self.streams: dict[int, LiveStream] = {}
        self._lock = threading.Lock()
        self._sweeper: threading.Thread | None = None

    def file(self, cam_id: int, url: str, name: str) -> Path | None:
        """The playlist or a piece of it; starts the stream when it isn't running."""
        with self._lock:
            stream = self.streams.get(cam_id)
            if stream and (stream.proc.poll() is not None or stream.url != url):
                stream.stop()
                self.streams.pop(cam_id)
                stream = None
            if stream is None:
                if name != "live.m3u8":
                    return None
                stream = self.streams[cam_id] = LiveStream(url, self.base / str(cam_id),
                                                           self.ffmpeg)
                self._start_sweeper()
            stream.last_seen = time.monotonic()
        path = stream.folder / name
        if name == "live.m3u8":
            deadline = time.monotonic() + 12
            while not path.exists() and time.monotonic() < deadline \
                    and stream.proc.poll() is None:
                time.sleep(0.2)
        return path if path.is_file() else None

    def _start_sweeper(self) -> None:
        if self._sweeper and self._sweeper.is_alive():
            return
        self._sweeper = threading.Thread(target=self._sweep, daemon=True, name="live-sweeper")
        self._sweeper.start()

    def _sweep(self) -> None:
        while True:
            time.sleep(5)
            with self._lock:
                for cid, stream in list(self.streams.items()):
                    if time.monotonic() - stream.last_seen > IDLE_SECONDS:
                        self.streams.pop(cid).stop()
                if not self.streams:
                    self._sweeper = None
                    return

    def stop_all(self) -> None:
        with self._lock:
            for stream in self.streams.values():
                stream.stop()
            self.streams.clear()
