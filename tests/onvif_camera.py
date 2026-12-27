"""A pretend ONVIF camera with the habits of real ones."""
from __future__ import annotations

import base64
import hashlib
import re
import threading
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

WSDL = {"device": "http://www.onvif.org/ver10/device/wsdl",
        "media": "http://www.onvif.org/ver10/media/wsdl",
        "media2": "http://www.onvif.org/ver20/media/wsdl"}


class OnvifCamera:
    def __init__(self, login="wsse", user="viewer", password="s3cret&<Pa ss", clock=timedelta(),
                 host="127.0.0.1", port=0, says_host="", says_port=0, rtsp="", media=("media",),
                 services=True, picky=False, profiles=None, own_clock=False):
        self.login, self.user, self.password, self.clock = login, user, password, clock
        self.media, self.services, self.picky = media, services, picky
        self.own_clock = own_clock  # tells one time and checks logins against another
        self.profiles = profiles or [("small", "Sub", 640, 360, "V1"), ("tiny", "Tiny", 320, 180, "V1"),
                                     ("big", "Main", 2560, 1440, "V1")]
        self.calls: list[tuple[str, str]] = []  # (action, path)
        self.wrong_logins = 0
        cam = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                body = self.rfile.read(int(self.headers["Content-Length"])).decode()
                cam.answer(self, body)

            def do_GET(self):
                self.send_error(404)

            def log_message(self, *a):
                pass

        self.server = ThreadingHTTPServer((host, port), Handler)
        self.port = self.server.server_address[1]
        self.says = f"{says_host or host}:{says_port or self.port}"
        self.rtsp = rtsp or f"{says_host or host}:554"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.server.shutdown()
        self.server.server_close()

    # -- logins
    def _wsse_ok(self, body: str) -> bool:
        def part(name):
            m = re.search(rf"<{name}\b[^>]*>([^<]*)</{name}>", body)
            return m.group(1) if m else ""
        at = part("Created")
        if not at:
            return False
        made = datetime.fromisoformat(at.replace("Z", "+00:00"))
        mine = datetime.now(timezone.utc) + (timedelta() if self.own_clock else self.clock)
        want = base64.b64encode(hashlib.sha1(base64.b64decode(part("Nonce")) + at.encode()
                                             + self.password.encode()).digest()).decode()
        ok = part("Username") == self.user and part("Password") == want \
            and abs(made - mine) < timedelta(seconds=5)
        self.wrong_logins += not ok
        return ok

    def _digest_ok(self, h) -> bool:
        head = h.headers.get("Authorization", "")
        if not head.startswith("Digest"):
            return False
        f = dict(re.findall(r'(\w+)="?([^",]+)"?', head))
        def md5(s):
            return hashlib.md5(s.encode()).hexdigest()
        a1, a2 = md5(f"{self.user}:cam:{self.password}"), md5(f"POST:{h.path}")
        ok = f.get("response") == md5(f"{a1}:n1:{f['nc']}:{f['cnonce']}:auth:{a2}")
        self.wrong_logins += not ok
        return ok

    # -- answers
    def answer(self, h, body: str) -> None:
        action = re.search(r"<w:(\w+)", body).group(1)
        self.calls.append((action, h.path))
        free = action in ("GetSystemDateAndTime", "GetServices", "GetCapabilities")
        has_login = "UsernameToken" in body or "Authorization" in h.headers
        if self.picky and has_login and free:
            return self.fault(h, "ter:NotAuthorized", "Sender not Authorized")
        if self.login != "none" and not (free and not self.picky == "all"):
            ok = self._wsse_ok(body) if self.login == "wsse" and "UsernameToken" in body else (
                self._digest_ok(h) if self.login == "digest" else False)
            if not ok and self.login == "digest":
                return self.send(h, 401, "", {"WWW-Authenticate": 'Digest realm="cam", '
                                                                  'nonce="n1", qop="auth"'})
            if not ok:
                return self.fault(h, "ter:NotAuthorized", "Sender not Authorized")
        reply = getattr(self, "_" + action, None)
        text = reply(body, h.path) if reply else None
        if text is None:
            return self.fault(h, "ter:ActionNotSupported", "Not implemented")
        self.send(h, 200, f"<x:{action}Response>{text}</x:{action}Response>")

    def fault(self, h, code: str, reason: str) -> None:
        self.send(h, 400, f"<SOAP:Fault><SOAP:Code><SOAP:Value>SOAP:Sender</SOAP:Value>"
                          f"<SOAP:Subcode><SOAP:Value>{code}</SOAP:Value></SOAP:Subcode></SOAP:Code>"
                          f"<SOAP:Reason><SOAP:Text>{reason}</SOAP:Text></SOAP:Reason></SOAP:Fault>")

    def send(self, h, status: int, inner: str, headers=None) -> None:
        data = (f'\n<?xml version="1.0"?><SOAP:Envelope xmlns:SOAP="http://www.w3.org/2003/05/'
                f'soap-envelope" xmlns:x="urn:x" xmlns:tt="http://www.onvif.org/ver10/schema">'
                f"<SOAP:Body>{inner}</SOAP:Body></SOAP:Envelope>").encode() if inner else b""
        h.send_response(status)
        for k, v in (headers or {}).items():
            h.send_header(k, v)
        h.send_header("Content-Length", str(len(data)))
        h.end_headers()
        h.wfile.write(data)

    def _GetSystemDateAndTime(self, *_):
        t = datetime.now(timezone.utc) + self.clock
        return (f"<tt:UTCDateTime><tt:Time><tt:Hour>{t.hour}</tt:Hour><tt:Minute>{t.minute}"
                f"</tt:Minute><tt:Second>{t.second}</tt:Second></tt:Time><tt:Date><tt:Year>{t.year}"
                f"</tt:Year><tt:Month>{t.month}</tt:Month><tt:Day>{t.day}</tt:Day></tt:Date>"
                "</tt:UTCDateTime>")

    def _GetDeviceInformation(self, *_):
        return ("<x:Manufacturer>Example</x:Manufacturer><x:Model>EX-100</x:Model>"
                "<x:FirmwareVersion>1.2.3</x:FirmwareVersion><x:SerialNumber>SN998877</x:SerialNumber>")

    def _GetServices(self, *_):
        if not self.services:
            return None
        return "".join(f"<x:Service><x:Namespace>{WSDL[m]}</x:Namespace><x:XAddr>http://{self.says}"
                       f"/onvif/{m}_here</x:XAddr></x:Service>" for m in ("device", *self.media))

    def _GetCapabilities(self, *_):
        if "media" not in self.media:
            return "<tt:Capabilities/>"
        return (f"<tt:Capabilities><tt:Media><tt:XAddr>http://{self.says}/onvif/media_here</tt:XAddr>"
                "</tt:Media></tt:Capabilities>")

    def _GetProfiles(self, body, path):
        if "media" not in path:
            return None
        out = ""
        for token, name, w, h, source in self.profiles:
            enc = (f"<tt:Encoding>H264</tt:Encoding><tt:Resolution><tt:Width>{w}</tt:Width>"
                   f"<tt:Height>{h}</tt:Height></tt:Resolution>") if w else ""
            if "media2" in path:
                out += (f'<x:Profiles token="{token}"><x:Name>{name}</x:Name><x:Configurations>'
                        f"<x:VideoSource><tt:SourceToken>{source}</tt:SourceToken></x:VideoSource>"
                        f"<x:VideoEncoder>{enc}</x:VideoEncoder></x:Configurations></x:Profiles>")
            else:
                out += (f'<x:Profiles token="{token}"><tt:Name>{name}</tt:Name>'
                        f"<tt:VideoSourceConfiguration><tt:SourceToken>{source}</tt:SourceToken>"
                        f"</tt:VideoSourceConfiguration><tt:VideoEncoderConfiguration>{enc}"
                        "</tt:VideoEncoderConfiguration></x:Profiles>")
        return out

    def _GetStreamUri(self, body, path):
        token = re.search(r"ProfileToken>([^<]+)<", body).group(1)
        uri = f"rtsp://{self.rtsp}/{token}?a=1&amp;b=2"
        return f"<x:Uri>{uri}</x:Uri>" if "media2" in path else (
            f"<x:MediaUri><tt:Uri>{uri}</tt:Uri></x:MediaUri>")
