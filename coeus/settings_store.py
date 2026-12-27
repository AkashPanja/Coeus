"""Key/value settings stored in the DB, with defaults."""
from __future__ import annotations

from typing import Any

from sqlalchemy.orm import Session

from coeus.models import Setting

DEFAULTS: dict[str, Any] = {
    # Archive
    "archive.schedule_time": "01:30",
    "archive.max_part_hours": 11.9,
    "archive.gap_minutes": 2,
    "archive.split_on_gaps": False,
    "archive.keep_merged": "delete",  # delete|keep
    "archive.settle_minutes": 5,
    "archive.last_planned_day": "",  # YYYY-MM-DD; days after it are still to be queued
    # When joining or uploading fails: tries before the owner is told, and the wait between them
    "archive.max_tries": 3,
    "archive.retry_minutes": 10,
    "archive.retry_longer": True,  # wait longer after each try
    "archive.after_tries": "keep",  # an upload goes on every few hours, or "stop"
    # Coeus's own recordings (cameras without Surveillance Station)
    "recorder.keep_days": 7,
    "recorder.delete_rule": "uploaded",  # uploaded (only once on YouTube)|age|never
    # Cameras that are uploaded without keeping a copy: hours per video, and space they may use
    "recorder.upload_hours": 3,
    "recorder.max_gb": 50,
    # Video titles (coeus/youtube/names.py)
    "names.prefix": "",
    "names.date_format": "YYYY-MM-DD",
    "names.pattern": "{camera} — {date} (part {part}/{parts})",
    # Ask Docker Hub once a day whether there is a newer version
    "updates.check": True,
    "updates.newest": {},  # {"tag": ..., "at": when it was asked}
    # Recordings library: folder (relative to the mounted path) that holds the camera folders
    "library.root": "",
    # YouTube (accounts live in their own table; quota state is keyed by OAuth client id)
    "youtube.category_id": "22",
    "youtube.quota": {},  # {client_id: {"date": ..., "count": n, "blocked_until": iso}}
    # Live watching: how many cameras may be analysed continuously (NAS CPU budget)
    "live.max_cameras": 1,
    # The single gate setup of older versions, kept after it became an automation
    "gate": {},
    # Face recognition
    "faces.threshold": 0.363,
    "faces.dedupe_seconds": 60,
    # AI provider: which one is used, and the settings of each so switching keeps them
    "llm.provider": "none",  # none or a key of coeus.llm.providers.CATALOG
    "llm.configs": {},  # {provider: {"model", "api_key", "base_url"}}
    # Older versions had one set for all providers; see llm_choice()
    "llm.model": "",
    "llm.api_key": "",
    "llm.base_url": "",
    "llm.max_calls_per_hour": 60,
    # Home Assistant
    "ha.url": "",
    "ha.token": "",
    # Failure emails (SMTP)
    "mail.host": "",
    "mail.port": 587,
    "mail.security": "starttls",  # starttls|ssl|none
    "mail.user": "",
    "mail.password": "",
    "mail.from": "",
    "mail.to": "",
    "mail.sent": {},  # {problem key: when it was last mailed}
    # Events
    "events.retention_days": 30,
}

SECRET_KEYS = {"llm.api_key", "llm.configs", "ha.token", "mail.password"}


def get(db: Session, key: str) -> Any:
    row = db.get(Setting, key)
    if row is None:
        return DEFAULTS.get(key)
    return row.value


def set_(db: Session, key: str, value: Any) -> None:
    row = db.get(Setting, key)
    if row is None:
        db.add(Setting(key=key, value=value))
    else:
        row.value = value
    db.flush()


def mask(value: Any) -> str:
    if not value:
        return ""
    s = str(value)
    return "•" * 8 + s[-4:] if len(s) > 8 else "•" * 8


def llm_choice(cfg: dict[str, Any]) -> tuple[str, dict]:
    """The chosen AI provider and its settings, from a {key: value} settings dict.

    Before each provider had its own settings there was one shared set, where "openai" stood
    for anything that speaks its protocol. Those settings go on working.
    """
    name = cfg.get("llm.provider") or "none"
    configs = cfg.get("llm.configs") or {}
    if name in configs or name == "none":
        return name, configs.get(name) or {}
    old = {k: cfg.get(f"llm.{k}") or "" for k in ("model", "api_key", "base_url")}
    if name == "openai" and old["base_url"] and "api.openai.com" not in old["base_url"]:
        name = ("openrouter" if "openrouter.ai" in old["base_url"] else
                "grok" if "api.x.ai" in old["base_url"] or "api.grok.com" in old["base_url"] else
                "ollama" if ":11434" in old["base_url"] else "custom")
        if name in configs:
            return name, configs[name]
    return name, old
