"""ONVIF: ask a camera for its streams, so that nobody has to know their addresses.

Cameras differ a lot in how closely they follow the standard. This client therefore
  - reads the camera's clock first, because the login is only valid around the camera's own time,
  - knows both kinds of login (WS-Security digest and HTTP digest), never one in clear text,
  - looks on the usual ports when the given one doesn't speak ONVIF,
  - stays on the address the user typed when the camera names an internal or wrong one,
  - and speaks to cameras that only have the newer media service.

Whatever goes wrong ends in an OnvifError, whose text is for the user and never holds a password.
"""
from __future__ import annotations

import base64
import hashlib
import os
import re
import socket
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta, timezone
from urllib.parse import quote, urlsplit, urlunsplit

import httpx

DEVICE = "http://www.onvif.org/ver10/device/wsdl"
MEDIA1 = "http://www.onvif.org/ver10/media/wsdl"
MEDIA2 = "http://www.onvif.org/ver20/media/wsdl"
SCHEMA = "http://www.onvif.org/ver10/schema"
SOAP = "http://www.w3.org/2003/05/soap-envelope"
OASIS = "http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-"
USUAL_PORTS = (80, 2020, 8000, 8080, 8899)
DEVICE_PATH = "/onvif/device_service"
TIMEOUT = httpx.Timeout(8.0, connect=4.0)
WALL_PIXELS = 1280 * 720  # enough for a tile on the wall and for finding motion


class OnvifError(Exception):
    """kind: address|unreachable|port|login|answer|stream"""

    def __init__(self, kind: str, text: str):
        super().__init__(text)
        self.kind = kind
        self.steps: list[str] = []  # what was tried, for a report (coeus/report.py cleans it)


class _Refused(Exception):
    """The camera wants a login, or doesn't accept this one."""


class _Fault(Exception):
    """An answer that isn't the wanted one."""


@dataclass(frozen=True)
class Profile:
    token: str
    name: str
    width: int
    height: int
    source: str  # the camera behind a recorder with several
    uri: str = ""  # with the login in it

    @property
    def pixels(self) -> int:
        return self.width * self.height


@dataclass(frozen=True)
class Answer:
    port: int  # where ONVIF was found
    profiles: list[Profile]
    steps: list[str] = field(default_factory=list)

    @property
    def sources(self) -> list[str]:
        return list(dict.fromkeys(p.source for p in self.profiles))

    def streams(self, source: str = "") -> tuple[Profile, Profile | None]:
        """(the sharpest stream, a smaller one for the wall) of one camera."""
        mine = [p for p in self.profiles if p.source == source] or [
            p for p in self.profiles if p.source == self.sources[0]]
        mine.sort(key=lambda p: p.pixels, reverse=True)
        main = mine[0]
        small = [p for p in mine if 0 < p.pixels < main.pixels]
        return main, next((p for p in small if p.pixels <= WALL_PIXELS),
                          small[-1] if small else None)


# --- Addresses ------------------------------------------------------------------------------

def tidy_host(host: str, port: int) -> tuple[str, int]:
    """The host and port out of whatever was typed: an IP, "ip:port" or a whole address."""
    text = host.strip()
    try:
        p = urlsplit(text if "//" in text else f"//{text}")
        name, port = p.hostname or "", p.port or port
    except ValueError:
        name = ""
    if not re.fullmatch(r"[\w.-]+|[0-9a-fA-F:]+(%\w+)?", name) or not 0 < port < 65536:
        raise OnvifError("address", "That isn't a camera's address. It looks like 192.168.1.20.")
    return name, port


def _netloc(host: str, port: int | None) -> str:
    return (f"[{host}]" if ":" in host else host) + (f":{port}" if port else "")


def with_credentials(uri: str, user: str, password: str) -> str:
    p = urlsplit(uri)
    if not user or p.username:
        return uri
    login = f"{quote(user, safe='')}:{quote(password, safe='')}@"
    return urlunsplit(p._replace(netloc=login + _netloc(p.hostname or "", p.port)))


def _own(host: str) -> str:
    """Coeus's own address on the way to the camera; a container has one of its own."""
    try:
        with socket.socket(socket.AF_INET6 if ":" in host else socket.AF_INET,
                           socket.SOCK_DGRAM) as s:
            s.connect((host, 9))  # sends nothing
            return s.getsockname()[0]
    except OSError as err:
        return f"nowhere: {err}"


def _is_open(host: str, port: int, timeout: float = 2.0) -> bool:
    try:
        with socket.create_connection((host, port), timeout):
            return True
    except OSError:
        return False


def _reachable(uri: str, host: str) -> str:
    """The stream address, at the camera the user named if it answers there."""
    p = urlsplit(uri)
    try:
        port = p.port or 554
    except ValueError:
        port = 554
    login = p.netloc.rpartition("@")[0]
    places = list(dict.fromkeys([(host, port), (host, 554), (p.hostname or host, port)]))
    at = places[0] if len(places) == 1 else next(
        (pl for pl in places if _is_open(*pl)), places[0])
    return urlunsplit(p._replace(netloc=(login + "@" if login else "") + _netloc(*at)))


# --- SOAP -----------------------------------------------------------------------------------

def _escape(s: str) -> str:
    return (s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
            .replace('"', "&quot;"))


def _login_header(user: str, password: str, offset: timedelta) -> str:
    nonce = os.urandom(16)
    created = (datetime.now(timezone.utc) + offset).strftime("%Y-%m-%dT%H:%M:%SZ")
    digest = base64.b64encode(hashlib.sha1(
        nonce + created.encode() + password.encode()).digest()).decode()
    return (f'<s:Header><Security s:mustUnderstand="1" xmlns="{OASIS}wssecurity-secext-1.0.xsd">'
            f"<UsernameToken><Username>{_escape(user)}</Username>"
            f'<Password Type="{OASIS}username-token-profile-1.0#PasswordDigest">{digest}</Password>'
            f'<Nonce EncodingType="{OASIS}soap-message-security-1.0#Base64Binary">'
            f"{base64.b64encode(nonce).decode()}</Nonce>"
            f'<Created xmlns="{OASIS}wssecurity-utility-1.0.xsd">{created}</Created>'
            "</UsernameToken></Security></s:Header>")


def _name(el: ET.Element) -> str:
    return el.tag.rpartition("}")[2]


def _all(el: ET.Element | None, *path: str) -> list[ET.Element]:
    """Elements by name at any depth, whatever namespace the camera uses for them."""
    found = [el] if el is not None else []
    for name in path:
        found = [x for f in found for x in f.iter() if x is not f and _name(x) == name]
    return found


def _text(el: ET.Element | None, *path: str) -> str:
    return next(((x.text or "").strip() for x in _all(el, *path)), "")


def _number(el: ET.Element | None, *path: str) -> int:
    try:
        return int(float(_text(el, *path)))
    except ValueError:
        return 0


REFUSED = re.compile(r"not\s*authori[sz]ed|unauthori[sz]ed|failed\s*authentication|failed\s*check|"
                     r"authority failure|invalid\s*security|auth\w* fail|locked", re.I)


def _read(resp: httpx.Response) -> ET.Element:
    """The body of a SOAP answer."""
    try:
        root = ET.fromstring(resp.content.strip())
        soap = _name(root) == "Envelope"
    except ET.ParseError:
        root, soap = None, False
    if resp.status_code in (401, 403):
        raise _Refused
    if not soap:
        raise _Fault("not ONVIF")
    faults = _all(root, "Fault")
    if faults or resp.status_code >= 400:
        words = " ".join(t for t in (faults[0] if faults else root).itertext())
        if REFUSED.search(words):
            raise _Refused
        raise _Fault("the camera answered with an error")
    return next(iter(_all(root, "Body")), root)


class _Camera:
    def __init__(self, host: str, port: int, user: str, password: str, steps: list[str]):
        self.host, self.port, self.user, self.password = host, port, user, password
        self.steps = steps
        self.offset = timedelta()
        self.way: tuple[bool, bool, timedelta] | None = None  # the login that worked

    def url(self, path: str = DEVICE_PATH, port: int | None = None, scheme: str = "http") -> str:
        return f"{scheme}://{_netloc(self.host, port or self.port)}{path}"

    def _send(self, url: str, service: str, action: str, inner: str,
              way: tuple[bool, bool, timedelta] | None) -> httpx.Response:
        header, digest, offset = way or (False, False, timedelta())
        body = (f'<?xml version="1.0" encoding="UTF-8"?><s:Envelope xmlns:s="{SOAP}" '
                f'xmlns:tt="{SCHEMA}">'
                + (_login_header(self.user, self.password, offset) if header else "")
                + f'<s:Body><w:{action} xmlns:w="{service}">{inner}</w:{action}></s:Body>'
                  "</s:Envelope>")
        # Cameras at home have their own certificates, and no proxy is on the way to them.
        what = f"{action} at {url}, " + (
            "HTTP digest login" if digest else "no login" if not header else
            "ONVIF login" + (" with the camera's clock" if offset else ""))
        try:
            with httpx.Client(timeout=TIMEOUT, trust_env=False, verify=False) as client:
                resp = client.post(url, content=body.encode(), headers={
                    "Content-Type": "application/soap+xml; charset=utf-8; "
                                    f'action="{service}/{action}"', "Connection": "close"},
                    auth=httpx.DigestAuth(self.user, self.password) if digest else None)
        except httpx.HTTPError as err:
            self.steps.append(f"{what}: {type(err).__name__} {err}")
            raise
        good = resp.status_code < 300 and b"Fault" not in resp.content
        asks = resp.headers.get("www-authenticate", "").partition(" ")[0]
        self.steps.append(f"{what}: HTTP {resp.status_code}" + (
            f", asks for a {asks} login" if asks else "") + ("" if good else (
                f". It said: {' '.join(resp.text.split())[:700] or 'nothing'}")))
        return resp

    def open(self, url: str, service: str, action: str, inner: str = "") -> ET.Element:
        """A call that needs no login."""
        return _read(self._send(url, service, action, inner, None))

    def call(self, url: str, service: str, action: str, inner: str = "") -> ET.Element:
        """A call with the login. Few tries: many cameras lock after a handful of wrong ones."""
        if not self.user:
            return self.open(url, service, action, inner)
        if self.way:
            return _read(self._send(url, service, action, inner, self.way))
        way = (True, False, self.offset)
        resp = self._send(url, service, action, inner, way)
        try:
            body = _read(resp)
        except _Refused:
            if "digest" in resp.headers.get("www-authenticate", "").lower():
                way = (False, True, timedelta())
            elif abs(self.offset) > timedelta(seconds=5):  # it may check against another clock
                way = (True, False, timedelta())
            else:
                raise
            body = _read(self._send(url, service, action, inner, way))
        self.way = way
        return body

    def read_clock(self) -> None:
        now = datetime.now(timezone.utc)
        t = next(iter(_all(self.open(self.url(), DEVICE, "GetSystemDateAndTime"),
                           "UTCDateTime")), None)
        try:
            self.offset = datetime(
                _number(t, "Date", "Year"), _number(t, "Date", "Month"), _number(t, "Date", "Day"),
                _number(t, "Time", "Hour"), _number(t, "Time", "Minute"),
                min(59, _number(t, "Time", "Second")), tzinfo=timezone.utc) - now
        except ValueError:
            self.offset = timedelta()


# --- Finding the camera -----------------------------------------------------------------------

def _knock(cam: _Camera) -> str:
    """What is behind this port: onvif, login (perhaps ONVIF), other, closed, silent, unknown."""
    try:
        cam.read_clock()
        return "onvif"
    except _Refused:
        return "login"
    except _Fault as err:
        return "other" if str(err) == "not ONVIF" else "onvif"
    except httpx.ConnectError as err:
        text = str(err).lower()
        if "refused" in text:
            return "closed"
        return "unknown" if re.search(r"name|resolve|nodename|address family", text) else "silent"
    except httpx.TimeoutException as err:
        return "silent" if isinstance(err, httpx.ConnectTimeout) else "other"
    except (httpx.HTTPError, httpx.InvalidURL):
        return "other"


def _find(host: str, port: int, user: str, password: str, steps: list[str]) -> _Camera:
    first = _Camera(host, port, user, password, steps)
    seen = {port: _knock(first)}
    if seen[port] == "onvif":
        return first
    if seen[port] == "unknown":
        raise OnvifError("unreachable", f"There is no device called {host} in your network. "
                                        "Use the camera's IP address.")
    more = [_Camera(host, p, user, password, steps) for p in USUAL_PORTS if p != port]
    with ThreadPoolExecutor(max(1, len(more))) as pool:
        answers = list(pool.map(_knock, more))
    seen.update({c.port: a for c, a in zip(more, answers)})
    for want in ("onvif", "login"):
        for cam in [first, *more]:
            if seen[cam.port] == want:
                return cam
    if set(seen.values()) == {"silent"}:
        raise OnvifError("unreachable", f"Nothing answers at {host}. Check the IP address, and that "
                                        "the camera is on and in the same network as Coeus.")
    raise OnvifError("port", f"{host} is there, but doesn't speak ONVIF on port {port} or on the "
                             "usual ones. Switch ONVIF on in the camera's own app or web page, and "
                             "look up its port there.")


def _services(cam: _Camera) -> dict[str, list[str]]:
    """{media service: addresses to try}, on the host the user named."""
    where: dict[str, str] = {}
    inner = "<w:IncludeCapability>false</w:IncludeCapability>"
    for ask in (cam.open, cam.call):  # both questions should work without a login
        try:
            for s in _all(ask(cam.url(), DEVICE, "GetServices", inner), "Service"):
                where[_text(s, "Namespace").rstrip("/")] = _text(s, "XAddr")
        except _Refused:
            if ask == cam.call:
                break  # some refuse even the right login here; the next question tells
        except (_Fault, httpx.HTTPError):
            pass
        if not where.keys() & {MEDIA1, MEDIA2}:
            try:
                body = ask(cam.url(), DEVICE, "GetCapabilities", "<w:Category>All</w:Category>")
                where[MEDIA1] = _text(body, "Media", "XAddr")
                where[MEDIA2] = _text(body, "Media2", "XAddr")
            except (_Refused, _Fault, httpx.HTTPError):
                pass
        if any(where.get(m) for m in (MEDIA1, MEDIA2)):
            break
    out = {}
    for media, usual in ((MEDIA1, "/onvif/media_service"), (MEDIA2, "/onvif/media2_service")):
        urls = []
        if where.get(media):
            try:
                p = urlsplit(where[media])
                path = (p.path or DEVICE_PATH) + (f"?{p.query}" if p.query else "")
                if p.scheme == "https":
                    urls.append(cam.url(path, p.port or 443, "https"))
                else:
                    urls.append(cam.url(path, p.port or 80))
                urls.append(cam.url(path))
            except ValueError:
                pass
        if urls or not any(where.get(m) for m in (MEDIA1, MEDIA2)):
            out[media] = list(dict.fromkeys([*urls, cam.url(usual), cam.url()]))
    return out


def _profiles(cam: _Camera, media: str, urls: list[str]) -> list[Profile]:
    """The streams of one media service."""
    inner = "<w:Type>All</w:Type>" if media == MEDIA2 else ""
    found: list[tuple[Profile, str]] = []
    url = ""
    for url in urls:
        try:
            body = cam.call(url, media, "GetProfiles", inner)
        except (_Fault, httpx.HTTPError):
            continue
        for p in _all(body, "Profiles"):
            enc = next(iter(_all(p, "VideoEncoderConfiguration") or _all(p, "VideoEncoder")), None)
            found.append((Profile(p.get("token", ""), _text(p, "Name") or p.get("token", ""),
                                  _number(enc, "Resolution", "Width"),
                                  _number(enc, "Resolution", "Height"), _text(p, "SourceToken")),
                          _text(enc, "Encoding").upper()))
        if found:
            break
    # Leave out sound and data, and single pictures, unless there is nothing else.
    for keep in (lambda x: x[0].pixels, lambda x: x[1] != "JPEG"):
        found = [x for x in found if keep(x)] or found
    out, refused = [], False
    for prof, _ in found:
        token = f"<w:ProfileToken>{_escape(prof.token)}</w:ProfileToken>"
        try:
            uri = _text(cam.call(url, media, "GetStreamUri", (
                f"<w:Protocol>RTSP</w:Protocol>{token}" if media == MEDIA2 else
                "<w:StreamSetup><tt:Stream>RTP-Unicast</tt:Stream><tt:Transport><tt:Protocol>RTSP"
                f"</tt:Protocol></tt:Transport></w:StreamSetup>{token}")), "Uri")
        except _Refused:
            refused = True
            break
        except (_Fault, httpx.HTTPError):
            continue
        if uri.lower().startswith(("rtsp://", "rtsps://")):
            out.append(replace(prof, uri=uri))
    if refused and not out:
        raise _Refused
    return out


def ask(host: str, port: int, user: str, password: str) -> Answer:
    """Ask a camera for its streams. Raises OnvifError with a text for the user."""
    steps: list[str] = []
    try:
        return _ask(host, port, user.strip(), password, steps)
    except OnvifError as err:
        err.steps = steps
        raise


def _describe(cam: _Camera) -> None:
    """Note make, model and firmware for a report."""
    try:
        ask_it = cam.call if cam.way or not cam.user else cam.open
        d = ask_it(cam.url(), DEVICE, "GetDeviceInformation")
        cam.steps.append("Camera: " + ", ".join(filter(None, (
            _text(d, "Manufacturer"), _text(d, "Model"), _text(d, "FirmwareVersion")))))
    except (_Refused, _Fault, httpx.HTTPError):
        pass


def _ask(host: str, port: int, user: str, password: str, steps: list[str]) -> Answer:
    host, port = tidy_host(host, port)
    steps.append(f"Camera at {host}, port {port}, {'with' if user else 'without'} a username and "
                 f"{'with' if password else 'without'} a password. Coeus asks from {_own(host)}")
    cam = _find(host, port, user, password, steps)
    if abs(cam.offset) > timedelta(seconds=5):
        steps.append(f"The camera's clock is {timedelta(seconds=round(abs(cam.offset).total_seconds()))}"
                     f" {'ahead' if cam.offset > timedelta() else 'behind'}, taken into account")
    try:
        profiles: list[Profile] = []
        for media, urls in _services(cam).items():
            profiles = _profiles(cam, media, urls)
            if profiles:
                break
        _describe(cam)
    except _Refused:
        _describe(cam)
        raise OnvifError("login", (
            "The camera refused this username and password. Many cameras have separate accounts for "
            "ONVIF: add one in the camera's own app or web page. After several wrong tries some "
            "cameras refuse every login for a while." if user else
            "The camera wants a username and password.")) from None
    except (httpx.HTTPError, httpx.InvalidURL) as err:
        raise OnvifError("answer", "The camera stopped answering. Try again. "
                                   f"({type(err).__name__})") from None
    if not profiles:
        raise OnvifError("stream", "The camera speaks ONVIF, but names no video stream. Type its "
                                   "stream address instead.")
    fixed: dict[str, str] = {}
    out = []
    for p in profiles:
        at = urlsplit(p.uri).netloc
        if at not in fixed:
            fixed[at] = urlsplit(_reachable(p.uri, host)).netloc
        uri = urlunsplit(urlsplit(p.uri)._replace(netloc=fixed[at]))
        out.append(replace(p, uri=with_credentials(uri, user, password)))
        steps.append(f"Stream {p.name}, {p.width}x{p.height}: {p.uri}" + (
            f", used as {uri}" if uri != p.uri else ""))
    return Answer(cam.port, out, steps)
