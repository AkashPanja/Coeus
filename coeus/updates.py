"""Is there a newer version? Asks Docker Hub for the list of tags once a day, unless the owner
switched that off. The question holds nothing about this installation."""
from __future__ import annotations

import logging
import re
from datetime import datetime, timezone

import httpx

from coeus import settings_store as ss
from coeus.db import session_scope
from coeus.version import version

log = logging.getLogger(__name__)
IMAGE = "akashpanja/coeus"
TAGS = f"https://hub.docker.com/v2/repositories/{IMAGE}/tags?page_size=25&ordering=last_updated"


def look() -> None:
    """Remember the tag of the newest image."""
    mine, _ = version()
    with session_scope() as db:
        if not mine or not ss.get(db, "updates.check"):
            return
    try:
        tags = httpx.get(TAGS, timeout=15, headers={"User-Agent": "coeus"},
                         follow_redirects=True).raise_for_status().json()["results"]
        latest = next(t["digest"] for t in tags if t["name"] == "latest")
        tag = next(t["name"] for t in tags
                   if t["digest"] == latest and re.fullmatch(r"[0-9a-f]{7,40}", t["name"]))
    except Exception as err:  # noqa: BLE001 - no internet is no problem of Coeus
        log.info("could not look for a newer version: %s", type(err).__name__)
        return
    with session_scope() as db:
        ss.set_(db, "updates.newest", {"tag": tag, "seen_by": mine,
                                       "at": datetime.now(timezone.utc).isoformat()})


def newer(db) -> str:
    """The tag of a newer version than the running one, or ""."""
    mine, _ = version()
    found = ss.get(db, "updates.newest") or {}
    if not mine or found.get("seen_by") != mine or not ss.get(db, "updates.check"):
        return ""  # an answer from before an update says nothing about this version
    return "" if found["tag"] == mine else found["tag"]
