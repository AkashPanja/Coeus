"""Password hashing, session auth, CSRF and login throttling."""
from __future__ import annotations

import hmac
import logging
import secrets
import threading
import time

import bcrypt
from fastapi import Depends, HTTPException, Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from coeus.db import get_db
from coeus.models import User

log = logging.getLogger(__name__)


def hash_password(password: str) -> str:
    return bcrypt.hashpw(password.encode()[:72], bcrypt.gensalt()).decode()


def verify_password(password: str, hashed: str) -> bool:
    try:
        return bcrypt.checkpw(password.encode()[:72], hashed.encode())
    except ValueError:
        return False


class LoginThrottle:
    """Lock out a (ip, username) pair after N failures for `lock_seconds`.

    The username is also counted across all addresses, because an address can be faked
    (X-Forwarded-For) or changed.
    """

    def __init__(self, max_failures: int = 5, lock_seconds: int = 300,
                 max_failures_any_ip: int = 20):
        self.max_failures = max_failures
        self.max_failures_any_ip = max_failures_any_ip
        self.lock_seconds = lock_seconds
        self._fails: dict[str, list[float]] = {}
        self._lock = threading.Lock()

    def _key(self, ip: str, username: str) -> str:
        return f"{ip}|{username.lower()}"

    def _recent(self, key: str) -> int:
        now = time.monotonic()
        fails = [t for t in self._fails.get(key, []) if now - t < self.lock_seconds]
        if fails:
            self._fails[key] = fails
        else:
            self._fails.pop(key, None)
        return len(fails)

    def is_locked(self, ip: str, username: str) -> bool:
        with self._lock:
            return (self._recent(self._key(ip, username)) >= self.max_failures
                    or self._recent(self._key("*", username)) >= self.max_failures_any_ip)

    def fail(self, ip: str, username: str) -> None:
        with self._lock:
            for who in (ip, "*"):
                self._fails.setdefault(self._key(who, username), []).append(time.monotonic())

    def reset(self, ip: str, username: str) -> None:
        with self._lock:
            for who in (ip, "*"):
                self._fails.pop(self._key(who, username), None)


throttle = LoginThrottle()


def authenticate(db: Session, username: str, password: str) -> User | None:
    user = db.scalar(select(User).where(User.username == username))
    if user is None:
        # Spend similar time to avoid user enumeration by timing.
        verify_password(password, "$2b$12$" + "a" * 53)
        return None
    return user if verify_password(password, user.password_hash) else None


def new_session_key() -> str:
    return secrets.token_urlsafe(24)


def start_session(request: Request, user: User) -> None:
    """Sign `user` in on this browser, dropping whatever the old session held."""
    csrf = request.session.get("csrf")
    request.session.clear()
    request.session.update({"uid": user.id, "sk": user.session_key, "csrf": csrf})


def ensure_session_keys(db: Session) -> None:
    """Give users created before session keys existed one of their own."""
    for user in db.scalars(select(User).where((User.session_key == "")
                                              | User.session_key.is_(None))):
        user.session_key = new_session_key()


def persistent_secret(path) -> str:
    """A random signing key kept in the data folder, for when COEUS_SECRET_KEY isn't set."""
    if path.exists() and path.read_text().strip():
        return path.read_text().strip()
    key = secrets.token_hex(32)
    path.touch(mode=0o600)
    path.write_text(key)
    return key


def has_users(db: Session) -> bool:
    return db.scalar(select(User.id).limit(1)) is not None


def ensure_admin(db: Session, username: str, password: str) -> None:
    """Create the first admin from the environment, if a password is set there.

    Without one, the first visit shows the setup page instead (see routes_setup.py).
    """
    if not password or has_users(db):
        return
    db.add(User(username=username, password_hash=hash_password(password), is_admin=True,
                session_key=new_session_key()))
    db.flush()


# --- CSRF -----------------------------------------------------------------

def csrf_token(request: Request) -> str:
    tok = request.session.get("csrf")
    if not tok:
        tok = secrets.token_urlsafe(32)
        request.session["csrf"] = tok
    return tok


async def verify_csrf(request: Request) -> None:
    if request.method in ("GET", "HEAD", "OPTIONS"):
        return
    if request.url.path.startswith("/api/hooks/"):
        return  # machine-to-machine; authenticated by the secret token in the URL
    expected = request.session.get("csrf", "")
    sent = request.headers.get("x-csrf-token", "")
    if not sent:
        ctype = request.headers.get("content-type", "")
        if ctype.startswith(("application/x-www-form-urlencoded", "multipart/form-data")):
            form = await request.form()
            sent = str(form.get("csrf_token", ""))
    if not expected or not hmac.compare_digest(expected, sent):
        raise HTTPException(status_code=403, detail="CSRF token missing or invalid")


# --- Current user -----------------------------------------------------------

class LoginRequired(Exception):
    """Raised for browser requests without a session; handled by redirect to /login."""


def current_user(request: Request, db: Session = Depends(get_db, scope="function")) -> User:
    uid = request.session.get("uid")
    user = db.get(User, uid) if uid else None
    if user is not None and not hmac.compare_digest(str(request.session.get("sk") or ""),
                                                    user.session_key or "\0"):
        user = None
    if user is None:
        if request.url.path.startswith(("/api/", "/media/")):
            raise HTTPException(status_code=401, detail="Not authenticated")
        raise LoginRequired()
    return user


def admin_user(user: User = Depends(current_user)) -> User:
    if not user.is_admin:
        raise HTTPException(status_code=403, detail="Admin only")
    return user
