"""Text about a problem that the owner can copy and send to someone, without secrets in it."""
from __future__ import annotations

import base64
import re
from collections.abc import Iterable
from datetime import datetime, timezone
from html import escape
from typing import Any
from urllib.parse import quote, quote_plus, urlsplit

from sqlalchemy import select

from coeus import settings_store as ss
from coeus.version import text as version_text

GONE = "***"
WORDS = (r"pass(?:word|wd|phrase)?|pwd|psw|secret|client_secret|token|access_token|refresh_token|"
         r"id_token|api[_-]?key|authorization|cookie|credentials?")
PATTERNS = [
    # a login inside an address: everything up to the last @
    (re.compile(r"(\w+://)[^\s\"'<>]*@"), r"\1" + GONE + "@"),
    (re.compile(r"([?&;](?:key|auth|code|state|sig|signature|sid|session\w*|user(?:name)?|usr)=)"
                r"[^&\s\"'<>;]+", re.I), r"\1" + GONE),
    (re.compile(r"(<(?:[\w-]+:)?(?:Password|Nonce|Username|SerialNumber|HardwareId)\b[^>]*>)"
                r"[^<]*", re.I), r"\1" + GONE),
    (re.compile(r"\b(Bearer|Basic|Digest)\s+[\w.~+/=,\"-]{8,}[^\n]*", re.I), r"\1 " + GONE),
    (re.compile(rf"(\b\w*(?:{WORDS})[\"']?\s*[:=]\s*[\"']?)(?!\*\*\*)[^\s\"',;&<>{{}}]+", re.I),
     r"\1" + GONE),
    # Google's, and the usual shapes of other keys
    (re.compile(r"ya29\.[\w.-]+|\b1//[\w-]{10,}|GOCSPX-[\w-]+|AIza[\w-]{20,}|\b4/[\w-]{20,}|"
                r"\beyJ[\w-]+\.[\w-]+(?:\.[\w-]+)?|\b(?:sk|pk|xai|gsk|ghp|gho|dckr_pat)[-_][\w*-]{8,}"),
     GONE),
    (re.compile(r"(/api/(?:hooks|webhook)/(?:gate/)?)[^\s\"'<>?/]+"), r"\1" + GONE),
]


def _strings(value: Any) -> Iterable[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for v in value.values():
            yield from _strings(v)
    elif isinstance(value, (list, tuple)):
        for v in value:
            yield from _strings(v)


def in_address(url: str) -> list[str]:
    try:
        return [x for x in (urlsplit(url or "").password,) if x]
    except ValueError:
        return []


def known_secrets(db) -> list[str]:
    """Every secret that Coeus keeps, so that none can hide in an unexpected place."""
    from coeus.models import Automation, Camera, YouTubeAccount
    out: list[str] = []
    for cam in db.scalars(select(Camera)):
        out += [cam.onvif_password or "", *in_address(cam.rtsp_url), *in_address(cam.sub_rtsp_url)]
    for acct in db.scalars(select(YouTubeAccount)):
        for conf in (acct.client_config or {}, acct.credentials or {}):
            for part in (conf, *[v for v in conf.values() if isinstance(v, dict)]):
                out += [str(part[k]) for k in ("client_secret", "token", "refresh_token", "id_token")
                        if part.get(k)]
    out += [a.token or "" for a in db.scalars(select(Automation))]
    out += [str(ss.get(db, k) or "") for k in ("llm.api_key", "ha.token", "mail.password")]
    for conf in (ss.get(db, "llm.configs") or {}).values():
        out.append(str(conf.get("api_key") or ""))
    return [s for s in out if s]


def clean(text: str, secrets: Iterable[str] = ()) -> str:
    """The text without passwords, keys, tokens and logins."""
    forms = set()
    for s in secrets:
        if s:
            forms |= {s, quote(s, safe=""), quote(s), quote_plus(s), escape(s), escape(s, False),
                      base64.b64encode(s.encode()).decode()}
    for s in sorted(forms, key=len, reverse=True):
        # A very short one is only taken out where it stands alone.
        text = text.replace(s, GONE) if len(s) > 3 else re.sub(
            rf"(?<!\w){re.escape(s)}(?!\w)", GONE, text)
    for pattern, put in PATTERNS:
        text = pattern.sub(put, text)
    return text


def build(what: str, error: str, steps: Iterable[str] = (), secrets: Iterable[str] = ()) -> str:
    lines = [f"Coeus {version_text()}", f"{datetime.now(timezone.utc):%Y-%m-%d %H:%M} UTC", "",
             what, f"Problem: {error}"]
    steps = list(steps)
    if steps:
        lines += ["", "What was tried:", *(f"{n}. {s}" for n, s in enumerate(steps, 1))]
    return clean("\n".join(lines), secrets)[:12_000]
