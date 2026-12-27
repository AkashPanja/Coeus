"""Failure emails over SMTP.

Every problem has a key. A key is mailed once, then again only after REPEAT_HOURS if it is
still going on, so one lasting failure never floods the inbox.
"""
from __future__ import annotations

import logging
import smtplib
import ssl
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage

from coeus import settings_store as ss
from coeus.config import Settings
from coeus.db import session_scope

log = logging.getLogger(__name__)
REPEAT_HOURS = 24
TIMEOUT = 20


def mail_config() -> dict:
    with session_scope() as db:
        return {k.split(".", 1)[1]: ss.get(db, k) for k in ss.DEFAULTS if k.startswith("mail.")}


def is_configured(cfg: dict) -> bool:
    return bool(cfg.get("host") and cfg.get("to"))


def send(cfg: dict, subject: str, body: str, steps: list[str] | None = None) -> None:
    """Send one mail; raises with a readable reason when the server refuses."""
    steps = [] if steps is None else steps  # what went well, for a report
    msg = EmailMessage()
    msg["Subject"] = subject.replace("\n", " ")[:200]
    msg["From"] = cfg.get("from") or cfg.get("user") or cfg["to"].split(",")[0].strip()
    msg["To"] = cfg["to"]
    msg.set_content(body)
    host, port, how = cfg["host"], int(cfg.get("port") or 587), cfg.get("security") or "starttls"
    steps.append(f"Connecting to {host}, port {port}, security {how}")
    if how == "ssl":
        server = smtplib.SMTP_SSL(host, port, timeout=TIMEOUT,
                                  context=ssl.create_default_context())
    else:
        server = smtplib.SMTP(host, port, timeout=TIMEOUT)
    with server:
        steps.append("Connected")
        if how == "starttls":
            server.starttls(context=ssl.create_default_context())
            steps.append("Encrypted with STARTTLS")
        if cfg.get("user"):
            server.login(cfg["user"], cfg.get("password") or "")
            steps.append("Signed in")
        server.send_message(msg)


def problem(settings: Settings, key: str, subject: str, body: str) -> bool:
    """Tell the owner about a problem. True when a mail went out."""
    log.warning("%s: %s", subject, body.splitlines()[0] if body else "")
    cfg = mail_config()
    if not is_configured(cfg):
        return False
    now = datetime.now(timezone.utc)
    with session_scope() as db:
        sent = dict(ss.get(db, "mail.sent") or {})
    last = sent.get(key)
    if last and now - datetime.fromisoformat(last) < timedelta(hours=REPEAT_HOURS):
        return False
    link = settings.public_url.rstrip("/")
    if link:
        body += f"\n\nOpen Coeus: {link}"
    try:
        send(cfg, f"Coeus: {subject}", body)
    except Exception as err:  # noqa: BLE001 - a mail problem must never stop the backup
        log.error("could not send the failure email: %s", type(err).__name__)
        return False
    _remember(key, now)
    return True


def solved(key: str) -> None:
    """Forget a problem, so the next time it happens is mailed at once."""
    with session_scope() as db:
        sent = dict(ss.get(db, "mail.sent") or {})
        if sent.pop(key, None):
            ss.set_(db, "mail.sent", sent)


def _remember(key: str, now: datetime) -> None:
    keep_from = now - timedelta(days=30)
    with session_scope() as db:
        sent = {k: v for k, v in (ss.get(db, "mail.sent") or {}).items()
                if datetime.fromisoformat(v) > keep_from}
        sent[key] = now.isoformat()
        ss.set_(db, "mail.sent", sent)
