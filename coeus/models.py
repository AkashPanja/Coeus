from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from sqlalchemy import (JSON, Boolean, DateTime, Float, ForeignKey, Integer, LargeBinary,
                        String, Text, UniqueConstraint)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from coeus.db import Base


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class User(Base):
    __tablename__ = "users"
    id: Mapped[int] = mapped_column(primary_key=True)
    username: Mapped[str] = mapped_column(String(64), unique=True)
    password_hash: Mapped[str] = mapped_column(String(128))
    is_admin: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    # Random per user and copied into the session cookie: changing it signs the user out
    # everywhere, and a deleted user's cookie never fits whoever gets the same id next.
    session_key: Mapped[str] = mapped_column(String(64), default="")
    # What a viewer may see. Admins always see every camera.
    all_cameras: Mapped[bool] = mapped_column(Boolean, default=True)
    camera_ids: Mapped[list | None] = mapped_column(JSON, nullable=True)
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    def can_see(self, camera_id: int | None) -> bool:
        if self.is_admin or self.all_cameras:
            return True
        return camera_id is not None and camera_id in (self.camera_ids or [])


class Setting(Base):
    __tablename__ = "settings"
    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[Any] = mapped_column(JSON)


class Camera(Base):
    __tablename__ = "cameras"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(128), unique=True)
    # Live monitoring
    monitor_enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    rtsp_url: Mapped[str] = mapped_column(String(512), default="")
    sub_rtsp_url: Mapped[str] = mapped_column(String(512), default="")
    # Where the two addresses come from: typed in, or the camera's own answer (coeus/feeds.py).
    feed: Mapped[str] = mapped_column(String(16), default="rtsp")  # rtsp|onvif
    onvif_source: Mapped[str] = mapped_column(String(128), default="")  # one camera of a recorder
    onvif_error: Mapped[str] = mapped_column(Text, default="")  # why the last question failed
    onvif_host: Mapped[str] = mapped_column(String(128), default="")
    onvif_port: Mapped[int] = mapped_column(Integer, default=80)
    onvif_user: Mapped[str] = mapped_column(String(128), default="")
    onvif_password: Mapped[str] = mapped_column(String(128), default="")
    detect_fps: Mapped[float] = mapped_column(Float, default=5.0)
    face_mode: Mapped[str] = mapped_column(String(32), default="local")  # local|llm|local+llm|off
    cooldown_s: Mapped[int] = mapped_column(Integer, default=30)
    # How the picture is turned on screen (cameras are often mounted sideways): 0|90|180|270
    rotate: Mapped[int] = mapped_column(Integer, default=0)
    position: Mapped[int] = mapped_column(Integer, default=0)  # order on the wall
    # Who records: an existing Surveillance Station folder, or Coeus itself.
    source: Mapped[str] = mapped_column(String(16), default="folder")  # folder|coeus
    # Recorded by Coeus, uploaded in parts through the day, and deleted once YouTube has it.
    upload_only: Mapped[bool] = mapped_column(Boolean, default=False)
    # Archive
    recording_folder: Mapped[str] = mapped_column(String(256), default="")
    archive_enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    yt_title_template: Mapped[str] = mapped_column(
        String(256), default="{camera} — {date} (part {part}/{parts})")
    # Its own choices for video titles; blank means the general ones in Settings.
    yt_name: Mapped[str] = mapped_column(String(100), default="")
    yt_prefix: Mapped[str] = mapped_column(String(60), default="")
    yt_date_format: Mapped[str] = mapped_column(String(40), default="")
    # Whether new uploads are public. Only the confirmation page sets it (routes.py).
    yt_public: Mapped[bool] = mapped_column(Boolean, default=False)
    # From the first version, which ignored it. Never read: a value left in an old database
    # must not make anything public.
    yt_privacy: Mapped[str] = mapped_column(String(16), default="private")
    yt_playlist_id: Mapped[str] = mapped_column(String(64), default="")
    # Playlist Coeus created for this camera, and the account it belongs to (a playlist
    # lives on one channel, so switching accounts means a new playlist).
    yt_playlist_account_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    yt_account_id: Mapped[int | None] = mapped_column(
        ForeignKey("youtube_accounts.id", ondelete="SET NULL"), nullable=True)

    zones: Mapped[list[Zone]] = relationship(back_populates="camera", cascade="all, delete-orphan")


class YouTubeAccount(Base):
    """One connected YouTube channel. Quota is shared by accounts using the same OAuth client
    (same Google Cloud project), so quota bookkeeping is keyed by client_id."""
    __tablename__ = "youtube_accounts"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(128), unique=True)
    client_config: Mapped[dict] = mapped_column(JSON, default=dict)
    credentials: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    channel_title: Mapped[str] = mapped_column(String(256), default="")
    channel_id: Mapped[str] = mapped_column(String(64), default="")
    daily_upload_limit: Mapped[int] = mapped_column(Integer, default=100)
    last_test_ok: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    last_test_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_test_detail: Mapped[str] = mapped_column(Text, default="")
    # Set when Google rejects the saved sign-in; uploads wait until the account is reconnected.
    auth_error: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    @property
    def client_id(self) -> str:
        cfg = self.client_config or {}
        return (cfg.get("installed") or cfg.get("web") or {}).get("client_id", "")

    @property
    def connected(self) -> bool:
        return bool(self.credentials)


class Zone(Base):
    __tablename__ = "zones"
    id: Mapped[int] = mapped_column(primary_key=True)
    camera_id: Mapped[int] = mapped_column(ForeignKey("cameras.id", ondelete="CASCADE"))
    name: Mapped[str] = mapped_column(String(64))
    kind: Mapped[str] = mapped_column(String(16), default="include")  # include|exclude
    points: Mapped[list] = mapped_column(JSON, default=list)  # [[x,y],...] normalised 0..1
    min_motion_ratio: Mapped[float] = mapped_column(Float, default=0.01)
    camera: Mapped[Camera] = relationship(back_populates="zones")


class Person(Base):
    __tablename__ = "persons"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(128), unique=True)
    notes: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    samples: Mapped[list[FaceSample]] = relationship(back_populates="person",
                                                     cascade="all, delete-orphan")


class FaceSample(Base):
    __tablename__ = "face_samples"
    id: Mapped[int] = mapped_column(primary_key=True)
    person_id: Mapped[int] = mapped_column(ForeignKey("persons.id", ondelete="CASCADE"))
    image_path: Mapped[str] = mapped_column(String(512))
    backend: Mapped[str] = mapped_column(String(32), default="sface")
    embedding: Mapped[bytes] = mapped_column(LargeBinary)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    person: Mapped[Person] = relationship(back_populates="samples")


class Rule(Base):
    __tablename__ = "rules"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(128))
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    event_types: Mapped[list] = mapped_column(JSON, default=list)   # empty = any
    camera_ids: Mapped[list] = mapped_column(JSON, default=list)    # empty = any
    zone_names: Mapped[list] = mapped_column(JSON, default=list)    # empty = any
    person_ids: Mapped[list] = mapped_column(JSON, default=list)    # empty = any
    time_start: Mapped[str] = mapped_column(String(5), default="")  # "HH:MM" local
    time_end: Mapped[str] = mapped_column(String(5), default="")
    days: Mapped[list] = mapped_column(JSON, default=list)          # 0=Mon..6=Sun, empty=any
    cooldown_s: Mapped[int] = mapped_column(Integer, default=60)
    actions: Mapped[list] = mapped_column(JSON, default=list)
    last_fired_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class Event(Base):
    __tablename__ = "events"
    id: Mapped[int] = mapped_column(primary_key=True)
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)
    camera_id: Mapped[int | None] = mapped_column(ForeignKey("cameras.id", ondelete="SET NULL"),
                                                  nullable=True)
    camera_name: Mapped[str] = mapped_column(String(128), default="")
    zone: Mapped[str] = mapped_column(String(64), default="")
    type: Mapped[str] = mapped_column(String(32), index=True)
    person_id: Mapped[int | None] = mapped_column(ForeignKey("persons.id", ondelete="SET NULL"),
                                                  nullable=True)
    person_name: Mapped[str] = mapped_column(String(128), default="")
    confidence: Mapped[float] = mapped_column(Float, default=0.0)
    snapshot_path: Mapped[str] = mapped_column(String(512), default="")
    face_path: Mapped[str] = mapped_column(String(512), default="")
    description: Mapped[str] = mapped_column(Text, default="")
    extra: Mapped[dict] = mapped_column(JSON, default=dict)


class ActionLog(Base):
    __tablename__ = "action_logs"
    id: Mapped[int] = mapped_column(primary_key=True)
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    event_id: Mapped[int | None] = mapped_column(ForeignKey("events.id", ondelete="CASCADE"),
                                                 nullable=True)
    rule_id: Mapped[int | None] = mapped_column(ForeignKey("rules.id", ondelete="SET NULL"),
                                                nullable=True)
    action_type: Mapped[str] = mapped_column(String(32))
    ok: Mapped[bool] = mapped_column(Boolean, default=False)
    detail: Mapped[str] = mapped_column(Text, default="")


class ArchiveJob(Base):
    __tablename__ = "archive_jobs"
    __table_args__ = (UniqueConstraint("camera_folder", "day", "part"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    camera_folder: Mapped[str] = mapped_column(String(256))
    day: Mapped[str] = mapped_column(String(10))  # YYYY-MM-DD
    part: Mapped[int] = mapped_column(Integer, default=1)
    parts: Mapped[int] = mapped_column(Integer, default=1)
    # pending -> merging -> merged -> uploading -> done | failed | cancelled
    status: Mapped[str] = mapped_column(String(16), default="pending", index=True)
    segments: Mapped[list] = mapped_column(JSON, default=list)  # [{path,start,duration}]
    gaps: Mapped[list] = mapped_column(JSON, default=list)      # [[after_iso, seconds]]
    output_path: Mapped[str] = mapped_column(String(512), default="")
    duration_s: Mapped[float] = mapped_column(Float, default=0.0)
    upload_session_uri: Mapped[str] = mapped_column(Text, default="")
    video_id: Mapped[str] = mapped_column(String(32), default="")
    asked_public: Mapped[bool] = mapped_column(Boolean, default=False)  # how the upload began
    visibility: Mapped[str] = mapped_column(String(16), default="")  # what YouTube says it is
    title: Mapped[str] = mapped_column(String(128), default="")
    picture: Mapped[str] = mapped_column(String(16), default="")  # recorded size, "2560x1440"
    uploaded_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    uploaded_to: Mapped[int | None] = mapped_column(Integer, nullable=True)  # YouTubeAccount.id
    # "" until YouTube has finished with the video; then "yes", or "gone" if it isn't there.
    # Nothing local is deleted because of an upload before this says "yes".
    confirmed: Mapped[str] = mapped_column(String(16), default="")
    yt_failures: Mapped[int] = mapped_column(Integer, default=0)  # uploads YouTube couldn't use
    skipped: Mapped[list | None] = mapped_column(JSON, nullable=True)  # unreadable files
    cleaned: Mapped[bool] = mapped_column(Boolean, default=False)  # its files were deleted
    error: Mapped[str] = mapped_column(Text, default="")
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    # Failed tries in a row at the current step, and when the next one is due.
    failures: Mapped[int] = mapped_column(Integer, default=0)
    next_try_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow,
                                                 onupdate=utcnow)


class Clip(Base):
    """One recorded file, so the timeline doesn't have to read the disk every time."""
    __tablename__ = "clips"
    __table_args__ = (UniqueConstraint("folder", "name"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    folder: Mapped[str] = mapped_column(String(256), index=True)
    name: Mapped[str] = mapped_column(String(256))   # path inside the camera folder
    start: Mapped[float] = mapped_column(Float, index=True)  # epoch seconds
    duration: Mapped[float] = mapped_column(Float, default=0.0)
    measured: Mapped[bool] = mapped_column(Boolean, default=False)  # by ffprobe, not estimated
    size: Mapped[int] = mapped_column(Integer, default=0)
    mtime: Mapped[float] = mapped_column(Float, default=0.0)


class Automation(Base):
    """Look for an allowed person in one region of one camera, then call something.

    Starts when its own webhook address is called, when a person walks into the region, or both.
    """
    __tablename__ = "automations"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(128))
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    trigger: Mapped[str] = mapped_column(String(16), default="webhook")  # webhook|person|both
    token: Mapped[str] = mapped_column(String(64), default="", index=True)  # its address
    camera_id: Mapped[int | None] = mapped_column(ForeignKey("cameras.id", ondelete="SET NULL"),
                                                  nullable=True)
    # Where to look. region_id empty = the whole picture, unless region_gone is set: then the
    # region was deleted and the automation waits for a new one instead of looking everywhere.
    region_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    region_gone: Mapped[bool] = mapped_column(Boolean, default=False)
    # Who. Everyone in People has to be chosen on purpose; an empty list allows nobody.
    everyone: Mapped[bool] = mapped_column(Boolean, default=False)
    person_ids: Mapped[list] = mapped_column(JSON, default=list)
    method: Mapped[str] = mapped_column(String(16), default="local")  # local|llm|local+llm|both
    llm_image: Mapped[str] = mapped_column(String(8), default="face")  # face|frame
    llm_min_confidence: Mapped[float] = mapped_column(Float, default=0.75)
    max_llm_calls: Mapped[int] = mapped_column(Integer, default=3)
    window_s: Mapped[float] = mapped_column(Float, default=15.0)
    cooldown_s: Mapped[int] = mapped_column(Integer, default=30)
    action: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class GateCheck(Base):
    """One run of an automation (the table is older than automations, hence its name)."""
    __tablename__ = "gate_checks"
    id: Mapped[int] = mapped_column(primary_key=True)
    automation_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)
    trigger: Mapped[str] = mapped_column(String(16))   # webhook|person|manual
    outcome: Mapped[str] = mapped_column(String(16))   # matched|denied|no_match|no_face|... (older rows: opened)
    method: Mapped[str] = mapped_column(String(16), default="")
    person_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    person_name: Mapped[str] = mapped_column(String(128), default="")
    confidence: Mapped[float] = mapped_column(Float, default=0.0)
    source: Mapped[str] = mapped_column(String(16), default="")  # on-device|llm|both
    snapshot_path: Mapped[str] = mapped_column(String(512), default="")
    action_ok: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    detail: Mapped[str] = mapped_column(Text, default="")
    duration_ms: Mapped[int] = mapped_column(Integer, default=0)
    llm_calls: Mapped[int] = mapped_column(Integer, default=0)
