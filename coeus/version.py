"""Which Coeus is running. The published image carries its commit and build time (Dockerfile)."""
from __future__ import annotations

import os
from datetime import datetime


def version() -> tuple[str, datetime | None]:
    """(tag on Docker Hub, when it was built); ("", None) for a copy built from source."""
    try:
        built = datetime.fromisoformat(os.environ.get("COEUS_BUILT", ""))
    except ValueError:
        built = None
    return os.environ.get("COEUS_VERSION", "").strip(), built


def text() -> str:
    tag, built = version()
    return (tag or "built from source") + (f", built {built:%Y-%m-%d %H:%M %Z}" if built else "")
