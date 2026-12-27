"""Coeus entry point: FastAPI app with background workers."""
from __future__ import annotations

import logging
import time
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, Request
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware.sessions import SessionMiddleware

from coeus import version
from coeus.automations import carry_over_gate
from coeus.config import Settings, get_settings
from coeus.db import init_engine, session_scope
from coeus.security import (LoginRequired, ensure_admin, ensure_session_keys, has_users,
                            persistent_secret, verify_csrf)

log = logging.getLogger("coeus")
# Whose X-Forwarded-For to believe: DSM's reverse proxy reaches the container through the
# Docker bridge. Anyone else could fake their address and dodge the login lockout.
TRUSTED_PROXIES = "127.0.0.1,172.16.0.0/12"


def create_app(settings: Settings | None = None) -> FastAPI:
    from coeus.web import (routes, routes_automations, routes_regions, routes_setup,
                           routes_wall, routes_youtube)
    settings = settings or get_settings()
    logging.basicConfig(level=logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    logging.getLogger("apscheduler").setLevel(logging.WARNING)  # it notes every run of every job
    log.info("Coeus version %s", version.text())
    settings.ensure_dirs()
    init_engine(settings.db_url)
    secret_key = settings.secret_key
    if secret_key.strip() in ("", "change-me", "replace-with-output-of-openssl-rand-hex-32"):
        secret_key = persistent_secret(settings.data_dir / "secret.key")
        log.warning("COEUS_SECRET_KEY is not set; using a random key kept in the data folder")

    with session_scope() as db:
        ensure_admin(db, settings.admin_user, settings.admin_password)
        ensure_session_keys(db)
        carry_over_gate(db)
        new_install = not has_users(db)
    if new_install:
        log.warning("No users yet: open Coeus in a browser within %d minutes to create the "
                    "admin account", routes_setup.WINDOW_MINUTES)

    from coeus.services import Runtime
    runtime = Runtime(settings)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        sched = None
        runtime.reload_gallery()
        if not settings.disable_workers:
            from coeus.jobs import archive
            from coeus.jobs.scheduler import build_scheduler
            archive.recover_interrupted()
            sched = build_scheduler(settings)
            sched.add_job(runtime.feeds.check, "interval", minutes=1, id="feeds",
                          max_instances=1, coalesce=True)
            sched.start()
            app.state.scheduler = sched
            runtime.sync_monitors()
        yield
        if sched:
            sched.shutdown(wait=False)
        runtime.shutdown()

    app = FastAPI(title="Coeus", lifespan=lifespan, docs_url=None, redoc_url=None,
                  dependencies=[Depends(verify_csrf)])
    app.state.settings = settings
    app.state.runtime = runtime
    app.state.scheduler = None
    app.state.reports = {}  # texts of pop-ups for the next page (web/common.py)
    app.state.started = time.monotonic()
    app.add_middleware(SessionMiddleware, secret_key=secret_key,
                       session_cookie="coeus_session", same_site="lax",
                       max_age=settings.session_max_age_days * 86400, https_only=False)

    @app.middleware("http")
    async def _security_headers(request: Request, call_next):
        response = await call_next(request)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
        response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
        return response

    from pathlib import Path
    app.mount("/static", StaticFiles(directory=str(Path(__file__).parent / "web" / "static")),
              name="static")

    @app.exception_handler(LoginRequired)
    async def _login_redirect(request: Request, exc: LoginRequired):
        if routes_setup.needed():
            return RedirectResponse("/setup", status_code=303)
        return RedirectResponse(f"/login?next={request.url.path}", status_code=303)

    @app.exception_handler(RequestValidationError)
    async def _wrong_address(request: Request, exc: RequestValidationError):
        if request.method == "GET" and not request.url.path.startswith(("/api/", "/media/")):
            return await _error_page(request, StarletteHTTPException(404))
        return await request_validation_exception_handler(request, exc)

    @app.exception_handler(StarletteHTTPException)
    async def _error_page(request: Request, exc: StarletteHTTPException):
        """People get a page, programs get JSON."""
        path = request.url.path
        wants_page = "text/html" in request.headers.get("accept", "") and not path.startswith(
            ("/api/", "/media/", "/static/"))
        if not wants_page:
            return JSONResponse({"detail": exc.detail}, status_code=exc.status_code)
        from coeus.web.common import render
        titles = {403: "You can't open this", 404: "There's nothing here"}
        texts = {"CSRF token missing or invalid": "This page was open too long. Go back, reload "
                 "it, and try again.", "Admin only": "Only an admin of this Coeus can do that.",
                 "Not Found": "The page may have moved, or the address has a typo."}
        page = render(request, "error.html", user=None, title=titles.get(exc.status_code, "That didn't work"),
                      detail=texts.get(str(exc.detail), exc.detail))
        page.status_code = exc.status_code
        return page

    @app.get("/healthz", include_in_schema=False)
    def healthz():
        return JSONResponse({"ok": True})

    app.include_router(routes_setup.router)
    app.include_router(routes_wall.router)
    app.include_router(routes_regions.router)
    app.include_router(routes.router)
    app.include_router(routes_youtube.router)
    app.include_router(routes_automations.router)
    return app


def run() -> None:  # pragma: no cover
    import uvicorn
    uvicorn.run("coeus.main:create_app", factory=True, host="0.0.0.0", port=8765,
                proxy_headers=True, forwarded_allow_ips=TRUSTED_PROXIES)


if __name__ == "__main__":  # pragma: no cover
    run()
