"""First run: create the admin account. Cameras, YouTube and email come later, inside the app.

Whoever opens a brand-new install first becomes its admin, so the page only works for a while
after Coeus starts. After that, restarting the container (which only the owner can do) opens
it again. With any user in the database the page is gone for good.
"""
from __future__ import annotations

import threading
import time

from fastapi import APIRouter, Form, HTTPException, Request

from coeus.db import session_scope
from coeus.models import User
from coeus.security import hash_password, has_users, new_session_key, start_session
from coeus.web.common import flash, redirect, render

router = APIRouter()
WINDOW_MINUTES = 30
_once = threading.Lock()


def needed() -> bool:
    with session_scope() as db:
        return not has_users(db)


def is_open(request: Request) -> bool:
    return time.monotonic() - request.app.state.started < WINDOW_MINUTES * 60


@router.get("/setup")
def setup_page(request: Request):
    if not needed():
        return redirect("/login")
    return render(request, "setup.html", user=None, open=is_open(request), minutes=WINDOW_MINUTES)


@router.post("/setup")
def setup(request: Request, username: str = Form(...), password: str = Form(...),
          repeat: str = Form(...)):
    if not is_open(request):
        raise HTTPException(403, "Restart Coeus to open the setup page again")
    username = username.strip()[:64]
    problem = ("Choose a username" if not username else
               "The password needs at least 8 characters" if len(password) < 8 else
               "The two passwords don't match" if password != repeat else "")
    if problem:
        return render(request, "setup.html", user=None, open=True, minutes=WINDOW_MINUTES,
                      error=problem, username=username)
    with _once, session_scope() as db:
        if has_users(db):
            raise HTTPException(403, "Coeus is already set up")
        user = User(username=username, password_hash=hash_password(password), is_admin=True,
                    session_key=new_session_key())
        db.add(user)
        db.flush()
        start_session(request, user)
    flash(request, f"Welcome, {username}. You're the admin of this Coeus.")
    return redirect("/")
