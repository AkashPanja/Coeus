from __future__ import annotations

import secrets

from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from fastapi import Request
from fastapi.responses import RedirectResponse
from fastapi.templating import Jinja2Templates

from coeus.config import get_settings
from coeus.security import csrf_token

templates = Jinja2Templates(directory=str(Path(__file__).parent / "templates"))


def _localtime(value, fmt: str = "%Y-%m-%d %H:%M:%S") -> str:
    if not value:
        return ""
    if isinstance(value, str):
        value = datetime.fromisoformat(value)
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(ZoneInfo(get_settings().timezone)).strftime(fmt)


def _filesize(n) -> str:
    n = float(n or 0)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            return f"{n:.0f} {unit}" if unit in ("B", "KB") else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} TB"


def _duration(sec) -> str:
    sec = int(sec or 0)
    h, rem = divmod(sec, 3600)
    return f"{h}h {rem // 60:02d}m"


def _dayname(day: str) -> str:
    """2026-12-25 as "Fri 25 Dec"."""
    try:
        return datetime.strptime(day, "%Y-%m-%d").strftime("%a %d %b")
    except ValueError:
        return day


def _epoch(value) -> int:
    return int((value if value.tzinfo else value.replace(tzinfo=timezone.utc)).timestamp())


templates.env.filters["dayname"] = _dayname
templates.env.filters["epoch"] = _epoch
templates.env.filters["localtime"] = _localtime
templates.env.filters["filesize"] = _filesize
templates.env.filters["duration"] = _duration
templates.env.globals["csrf_token"] = csrf_token


def render(request: Request, name: str, **ctx):
    ctx.setdefault("user", getattr(request.state, "user", None))
    ctx.setdefault("flash", _flash_of(request))
    return templates.TemplateResponse(request, name, ctx)


def flash(request: Request, message: str, kind: str = "ok", report: str = "") -> None:
    """A message for the next page. A report opens as a pop-up that can be copied."""
    request.session["flash"] = {"message": message, "kind": kind}
    if report:  # too long for the cookie that holds the session
        reports = request.app.state.reports
        key = secrets.token_urlsafe(8)
        reports[key] = report
        while len(reports) > 20:
            reports.pop(next(iter(reports)), None)
        request.session["flash"]["report"] = key


def _flash_of(request: Request) -> dict | None:
    found = request.session.pop("flash", None)
    if found and found.get("report"):
        found["report"] = request.app.state.reports.pop(found["report"], "")
    return found


def redirect(url: str) -> RedirectResponse:
    return RedirectResponse(url, status_code=303)
