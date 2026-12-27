import sys, os, json, time, asyncio, threading, types, io
sys.path[:0] = ["/app", "/lib2"]
os.environ.update(TZ="UTC", COEUS_TIMEZONE="UTC", COEUS_DATA_DIR="/home/claude/run/new/data", COEUS_RECORDINGS_DIR="/rec",
                  COEUS_DISABLE_WORKERS="1")
LOG = []
# --- stand-ins for what a browser tab doesn't have: threads, ffmpeg, networks ---
import anyio.to_thread
async def run_sync(fn, *a, **k): return fn(*a)
anyio.to_thread.run_sync = run_sync
import starlette.concurrency
def t_start(self):
    if self.name == "live-sweeper" or self.name[:4] in ("cam-", "rec-"): LOG.append("start " + self.name); return
    async def go():
        await asyncio.sleep(.05)
        try: self.run()
        except Exception as e: LOG.append(f"thread {self.name}: {e!r}")
    self._ran = True
    if self.name == "latest-frame": return
    asyncio.get_event_loop().create_task(go())
threading.Thread.start = t_start
import subprocess, shutil
CAMS = sorted(p for p in os.listdir("/media0") if p.endswith(".jpg") and p[0].isdigit())
def jpg_of(src):
    for i, c in enumerate(CAMS):
        if f"cam{i}" in src: return open(f"/media0/{c}", "rb").read()
    for i, n in enumerate(["Front Door", "Street", "Back Garden", "Garage"]):
        if n in src: return open(f"/media0/{CAMS[i]}", "rb").read()
def fake_run(cmd, **k):
    text = " ".join(map(str, cmd)); o = b""; LOG.append("run " + text[:150])
    if "ffprobe" in str(cmd[0]):
        o = b'{"format":{"duration":"20.0"},"streams":[{"codec_type":"video","codec_name":"h264","width":960,"height":540,"pix_fmt":"yuv420p","time_base":"1/12800"}]}'
    elif "-vframes" in cmd or "image2" in text or "mjpeg" in text or "-frames:v" in cmd:
        o = jpg_of(text)
        if o is None: raise subprocess.CalledProcessError(1, cmd)
    else:
        shutil.copyfile("/media0/clip0.mp4", str(cmd[-1]))
    if k.get("text"): o = o.decode()
    return types.SimpleNamespace(stdout=o, stderr="" if k.get("text") else b"", returncode=0)
subprocess.run = fake_run
class FakePopen:
    def __init__(self, cmd, **k):
        self.pid = 1; self.rc = None; out = str(cmd[-1]); LOG.append("popen " + " ".join(map(str, cmd))[:120])
        if out.endswith(".m3u8"):
            self.dir, self.t0 = os.path.dirname(out), time.time(); self.c = next((i for i in range(4) if f"cam{i}" in " ".join(map(str, cmd))), 0)
            asyncio.get_event_loop().create_task(self.feed())
    async def feed(self):
        n = 0
        while self.rc is None and os.path.isdir(self.dir):
            shutil.copyfile(f"/media0/live{self.c}/s{n%20:05d}.ts", f"{self.dir}/s{n:05d}.ts"); n += 1
            lo = max(0, n - 8)
            L = ["#EXTM3U", "#EXT-X-VERSION:6", "#EXT-X-TARGETDURATION:1", f"#EXT-X-MEDIA-SEQUENCE:{lo}"]
            for i in range(lo, n):
                if i % 20 == 0 and i: L.append("#EXT-X-DISCONTINUITY")
                L += ["#EXTINF:1.0,", f"s{i:05d}.ts"]
            open(f"{self.dir}/live.m3u8", "w").write("\n".join(L) + "\n")
            await asyncio.sleep(1 if n > 3 else 0)
    def poll(self): return self.rc
    def kill(self): self.rc = -9
    terminate = kill
    def wait(self, t=None): return self.rc
subprocess.Popen = FakePopen
import cv2, numpy as np
class Cap:
    def __init__(self, url, *a):
        d = jpg_of(url); self.f = None if d is None else cv2.imdecode(np.frombuffer(d, np.uint8), 1)
        LOG.append(f"camera {url} {'ok' if d else 'no'}")
    def isOpened(self): return self.f is not None
    def read(self): return (self.f is not None), (None if self.f is None else self.f.copy())
    def get(self, p): return 15.0
    def set(self, *a): return True
    def release(self): pass
cv2.VideoCapture = Cap
import httpx
SENT = []
def reply(req):
    body = req.read(); u = str(req.url); SENT.append([req.method, u, body[:200].decode("utf8", "replace")]); LOG.append(f"out {req.method} {u}")
    key = req.headers.get("authorization", "") + req.headers.get("x-api-key", "")
    if "bad" in key: return httpx.Response(401, json={"error": {"message": "Incorrect API key provided."}}, request=req)
    if "nowhere" in u: raise httpx.ConnectError("Name or service not known", request=req)
    say = "A red box on a grey wall."
    if b"json" in body and b"Reference" in body: say = '{"name":"Alex","confidence":0.95,"reason":"same face"}'
    if u.endswith("/messages") or "/messages?" in u:
        return httpx.Response(200, json={"id": "m", "type": "message", "role": "assistant", "model": "x", "content": [{"type": "text", "text": say}], "stop_reason": "end_turn", "stop_sequence": None, "usage": {"input_tokens": 1, "output_tokens": 1}}, request=req)
    if u.endswith("/chat/completions"): return httpx.Response(200, json={"choices": [{"message": {"content": say}}]}, request=req)
    if u.endswith("/api/"): return httpx.Response(200, json={"message": "API running."}, request=req)
    return httpx.Response(200, json={"ok": True}, request=req)
class T(httpx.BaseTransport):
    def __init__(self, *a, **k): pass
    def handle_request(self, req): return reply(req)
httpx.HTTPTransport = T
import httpx._client; httpx._client.HTTPTransport = T
try:
    import httpx2, httpx2._client
    class T2(httpx2.BaseTransport):
        def __init__(self, *a, **k): pass
        def handle_request(self, req):
            r = reply(req); return httpx2.Response(r.status_code, headers=dict(r.headers), content=r.content, request=req)
    httpx2.HTTPTransport = T2; httpx2._client.HTTPTransport = T2
except ImportError as e: LOG.append('no httpx2 ' + str(e))
import smtplib
MAILS = []
class SMTP:
    def __init__(self, host="", port=0, **k):
        LOG.append(f"mail server {host}:{port}")
        if "nowhere" in host: raise OSError("Name or service not known")
    def __enter__(self): return self
    def __exit__(self, *a): return False
    def login(self, u, p):
        if p == "bad": raise smtplib.SMTPAuthenticationError(535, b"wrong login")
    def send_message(self, m, *a, **k): MAILS.append(m.as_string()); return {}
    def sendmail(self, *a, **k): MAILS.append(str(a)); return {}
    def __getattr__(self, n): return lambda *a, **k: (250, b"ok")
smtplib.SMTP = smtplib.SMTP_SSL = SMTP
# --- sample footage: links to a few short clips, up to a minute ago ---
def footage(hours=5):
    now = int(time.time()) // 20 * 20
    for c, name in enumerate(["Front Door", "Street", "Back Garden", "Garage"]):
        for day in (0, 1, 2):
            n = int(hours * 180) if day == 0 else 30
            for i in range(n, 3, -1):
                s = now - day * 86400 - i * 20
                if day == 0 and c == 1 and 60 < i < 90: continue
                g = time.gmtime(s); d = f"/rec/surveillance/{name}/{time.strftime('%Y%m%d', g)}{'AM' if g.tm_hour < 12 else 'PM'}"
                os.makedirs(d, exist_ok=True)
                p = f"{d}/{name}-{time.strftime('%Y%m%d-%H%M%S', g)}-{s*1000}-7.mp4"
                if not os.path.exists(p):
                    shutil.copyfile(f"/media0/clip{c}.mp4", p) if day else os.link(f"/media0/clip{c}.mp4", p) if hasattr(os, "link") and 0 else open(p, "wb").write(b"x" * 9)
                    os.utime(p, (s + 20, s + 20))
def real(path):  # the listed clips are stubs; hand out the sample for that camera
    for c, name in enumerate(["Front Door", "Street", "Back Garden", "Garage"]):
        if f"/{name}/" in path: return f"/media0/clip{c}.mp4"
    return path
for f, n, m in json.load(open("/clips.json")):
    p = f"/rec/surveillance/{f}/{n}"; os.makedirs(os.path.dirname(p), exist_ok=True)
    open(p, "wb").write(b"x" * 9); os.utime(p, (m, m))
import coeus.recordings.clips as C
_fo = C.file_of
def file_of(root, clip):
    from pathlib import Path
    p = _fo(root, clip); return p and Path(real(str(p)))
C.file_of = file_of
import coeus.vision.faces as F, coeus.vision.people as P
class Faces(F.SFaceBackend):
    def _load(self): pass
    def detect(self, im):
        h, w = im.shape[:2]
        if im.std() < 3: return []
        s = min(h, w) // 3; b = (w // 2 - s // 2, h // 3, s, s)
        return [F.DetectedFace(b, .95, np.array([*b, *[0] * 10, .95], np.float32))]
    def embed(self, im, face): v = np.ones(128, np.float32); return F.normalise(v)
import coeus.services as S
S.SFaceBackend = Faces
P.PersonDetector.detect = lambda self, im: []
import coeus.automations as A
A.LatestFrame.__call__ = lambda self: self.cap.read()[1]
from coeus.main import create_app
APP = None
def start():
    global APP
    APP = create_app()
start()
async def handle(method, url, headers, body):
    path, _, q = url.partition("?")
    from urllib.parse import unquote
    H = [(k.lower().encode(), v.encode()) for k, v in headers] + [(b"host", b"coeus.local")]
    if body: H.append((b"content-length", str(len(body)).encode()))
    scope = {"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": method, "path": unquote(path), "raw_path": path.encode(),
             "query_string": q.encode(), "root_path": "", "scheme": "http", "headers": H, "client": ("10.0.0.2", 5), "server": ("coeus.local", 80), "app": APP}
    out = {"s": 0, "h": [], "b": []}; sent = False; done = asyncio.Event()
    async def receive():
        nonlocal sent
        if not sent: sent = True; return {"type": "http.request", "body": body or b"", "more_body": False}
        await done.wait(); return {"type": "http.disconnect"}
    async def send(m):
        if m["type"] == "http.response.start": out["s"] = m["status"]; out["h"] = [(a.decode(), b.decode("latin1")) for a, b in m["headers"]]
        elif m["type"] == "http.response.body":
            out["b"].append(bytes(m.get("body", b"")))
            if not m.get("more_body"): done.set()
    try: await APP(scope, receive, send)
    except Exception as e:
        import traceback; LOG.append("ERROR " + method + " " + url + "\n" + traceback.format_exc()[-1500:])
        if not out["s"]: out["s"] = 500; out["b"] = [repr(e).encode()]
    finally: done.set()
    return out["s"], out["h"], b"".join(out["b"])

def empty():
    from coeus.config import get_settings
    os.makedirs("/data2", exist_ok=True); os.environ["COEUS_DATA_DIR"] = "/data2"; get_settings.cache_clear(); start()
