"""YouTube OAuth (desktop-app 'paste the redirect URL' flow) and resumable uploads."""
from __future__ import annotations

import json
import logging
import random
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

log = logging.getLogger(__name__)

SCOPES = ["https://www.googleapis.com/auth/youtube.upload",
          "https://www.googleapis.com/auth/youtube"]
REDIRECT_URI = "http://localhost:1"
CHUNK_SIZE = 64 * 1024 * 1024
RETRIABLE_STATUS = {500, 502, 503, 504, 429}
TITLE_MAX = 100
DESCRIPTION_MAX = 5000


class QuotaExceeded(Exception):
    pass


class NotConnected(Exception):
    """The account has no working sign-in; it has to be connected again."""


class GaveUp(Exception):
    """The connection kept failing; the upload can continue later where it stopped."""


# --- OAuth --------------------------------------------------------------------

def _flow(client_config: dict, code_verifier: str | None = None):
    from google_auth_oauthlib.flow import Flow
    kwargs: dict[str, Any] = {"redirect_uri": REDIRECT_URI}
    if code_verifier:
        kwargs["code_verifier"] = code_verifier
    else:
        kwargs["autogenerate_code_verifier"] = True
    return Flow.from_client_config(client_config, scopes=SCOPES, **kwargs)


def normalise_client_config(raw: str | dict) -> dict:
    try:
        cfg = json.loads(raw) if isinstance(raw, str) else raw
    except ValueError:
        cfg = None
    if not isinstance(cfg, dict):
        raise ValueError("open the file you downloaded in a text editor and paste all of it, "
                         "from { to }.")
    if "installed" not in cfg and "web" not in cfg:
        raise ValueError("it has no 'installed' section. Create an OAuth client of type "
                         "'Desktop app' and paste its file.")
    return cfg


def start_authorization(client_config: dict) -> tuple[str, str, str]:
    """Return (auth_url, state, code_verifier)."""
    flow = _flow(client_config)
    url, state = flow.authorization_url(access_type="offline", prompt="consent",
                                        include_granted_scopes="true")
    return url, state, flow.code_verifier


def extract_code(pasted: str) -> str:
    pasted = pasted.strip()
    if pasted.startswith("http"):
        qs = parse_qs(urlparse(pasted).query)
        if "error" in qs:
            raise ValueError(f"the sign-in was refused there ({qs['error'][0]}). Sign in again and "
                             "allow everything it asks.")
        if "code" not in qs:
            raise ValueError("No 'code' parameter in the pasted URL")
        return qs["code"][0]
    return pasted


def finish_authorization(client_config: dict, code_verifier: str, pasted: str) -> dict:
    flow = _flow(client_config, code_verifier)
    flow.fetch_token(code=extract_code(pasted))
    return json.loads(flow.credentials.to_json())


def build_service(credentials_info: dict | None, on_refresh: Callable[[dict], None] | None = None):
    if not credentials_info:
        raise NotConnected("YouTube account is not connected")
    from google.auth.exceptions import RefreshError
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials
    from googleapiclient.discovery import build

    creds = Credentials.from_authorized_user_info(credentials_info, SCOPES)
    if not creds.valid:
        try:
            creds.refresh(Request())
        except RefreshError as err:
            if getattr(err, "retryable", False):
                raise GaveUp(str(err)) from err
            raise NotConnected(str(err)) from err
        if on_refresh:
            on_refresh(json.loads(creds.to_json()))
    return build("youtube", "v3", credentials=creds, cache_discovery=False)


def channel_title(service) -> str:
    resp = service.channels().list(part="snippet", mine=True).execute()
    items = resp.get("items", [])
    return items[0]["snippet"]["title"] if items else "(no channel)"


# --- Metadata -----------------------------------------------------------------

def render_title(template: str, **vars: Any) -> str:
    try:
        title = template.format(**vars)
    except (KeyError, IndexError, ValueError):
        title = f"{vars.get('camera')} {vars.get('date')} part {vars.get('part')}"
    title = title.replace("<", "").replace(">", "").strip()
    return title[:TITLE_MAX]


def build_description(camera: str, day: str, part: int, parts: int,
                      chapter_list: list[tuple[float, str]], gaps: list,
                      fmt_ts: Callable[[float], str]) -> str:
    lines = [f"{camera} — recordings for {day} (part {part} of {parts}).",
             "Archived automatically by Coeus.", ""]
    # YouTube chapters need: first at 0:00, >= 3 entries, each >= 10 s.
    usable = [c for i, c in enumerate(chapter_list)
              if i == 0 or c[0] - chapter_list[i - 1][0] >= 10]
    if len(usable) >= 3:
        lines.append("Chapters (wall-clock time):")
        lines += [f"{fmt_ts(off)} {label}" for off, label in usable]
        lines.append("")
    if gaps:
        lines.append("Recording gaps:")
        lines += [f"- after {after}: {int(sec // 60)} min missing" for after, sec in gaps]
    desc = "\n".join(lines).replace("<", "").replace(">", "")
    return desc[:DESCRIPTION_MAX]


# --- Upload -------------------------------------------------------------------

def _is_quota_error(err) -> bool:
    try:
        reasons = [e.get("reason") for e in json.loads(err.content)["error"]["errors"]]
    except Exception:  # noqa: BLE001
        reasons = []
    return any(r in ("quotaExceeded", "uploadLimitExceeded", "rateLimitExceeded",
                     "dailyLimitExceeded") for r in reasons)


def upload_video(service, path: Path, title: str, description: str, privacy: str = "private",
                 category_id: str = "22", resume_uri: str = "",
                 on_session: Callable[[str], None] | None = None,
                 on_progress: Callable[[float], None] | None = None,
                 max_retries: int = 10) -> str:
    """Upload with resumable chunks; returns the video id.

    YouTube makes a video public when it isn't told otherwise, so it always is.
    """
    from googleapiclient.errors import HttpError
    from googleapiclient.http import MediaFileUpload

    body = {
        "snippet": {"title": title, "description": description, "categoryId": category_id},
        "status": {"privacyStatus": "public" if privacy == "public" else "private",
                   "selfDeclaredMadeForKids": False},
    }
    media = MediaFileUpload(str(path), chunksize=CHUNK_SIZE, resumable=True,
                            mimetype="video/mp4")
    request = service.videos().insert(part="snippet,status", body=body, media_body=media,
                                      notifySubscribers=False)
    if resume_uri:
        # Ask the server how much it already has before sending more.
        request.resumable_uri = resume_uri
        request._in_error_state = True  # noqa: SLF001 - forces a status query in next_chunk

    response, retries, announced = None, 0, bool(resume_uri)
    while response is None:
        try:
            status, response = request.next_chunk()
            retries = 0
            if not announced and request.resumable_uri and on_session:
                on_session(request.resumable_uri)
                announced = True
            if status and on_progress:
                on_progress(status.progress())
        except HttpError as err:
            if err.resp.status in (403, 400) and _is_quota_error(err):
                raise QuotaExceeded(str(err)) from err
            if err.resp.status == 404 and resume_uri:
                # Session expired (they live about a week); start over.
                log.warning("resumable session expired, restarting upload")
                return upload_video(service, path, title, description, privacy, category_id,
                                    "", on_session, on_progress, max_retries)
            if err.resp.status not in RETRIABLE_STATUS:
                raise
            retries += 1
        except (OSError, ConnectionError) as err:
            log.warning("network error during upload: %s", err)
            retries += 1
        if retries:
            if retries > max_retries:
                raise GaveUp("the connection kept dropping")
            sleep = min(2 ** retries, 300) * (0.5 + random.random())
            log.info("retrying upload chunk in %.0fs", sleep)
            time.sleep(sleep)
    return response["id"]


def video_visibility(service, video_id: str) -> str:
    """public, unlisted or private, as YouTube has it now ("" if it doesn't say)."""
    items = service.videos().list(part="status", id=video_id).execute().get("items") or [{}]
    return str(items[0].get("status", {}).get("privacyStatus") or "")


def upload_states(service, video_ids: list[str]) -> dict[str, tuple[str, str]]:
    """{video id: (state, reason)}: processing, processed, failed, rejected or gone."""
    out = {v: ("gone", "") for v in video_ids}
    for i in range(0, len(video_ids), 50):
        resp = service.videos().list(part="status", id=",".join(video_ids[i:i + 50]),
                                     maxResults=50).execute()
        for item in resp.get("items", []):
            st = item.get("status", {})
            state = st.get("uploadStatus") or "uploaded"
            reason = st.get("rejectionReason") or st.get("failureReason") or ""
            out[item["id"]] = ({"uploaded": "processing", "deleted": "gone"}.get(state, state),
                               reason)
    return out


def make_private(service, video_id: str) -> None:
    service.videos().update(part="status", body={"id": video_id, "status": {
        "privacyStatus": "private", "selfDeclaredMadeForKids": False}}).execute()


def add_to_playlist(service, playlist_id: str, video_id: str) -> None:
    service.playlistItems().insert(part="snippet", body={"snippet": {
        "playlistId": playlist_id,
        "resourceId": {"kind": "youtube#video", "videoId": video_id}}}).execute()


def test_credentials(credentials_info: dict | None,
                     on_refresh: Callable[[dict], None] | None = None) -> dict:
    """Check the stored token works and can see a channel.

    Returns {"ok", "detail", "channel_title", "channel_id"}. Costs 1 quota unit.
    """
    try:
        service = build_service(credentials_info, on_refresh)
        resp = service.channels().list(part="snippet,status", mine=True).execute()
    except NotConnected as err:
        return {"ok": False, "detail": str(err), "channel_title": "", "channel_id": ""}
    except Exception as err:  # noqa: BLE001
        msg = str(err)
        if "invalid_grant" in msg:
            msg = ("Google rejected the saved token (revoked, or expired because the OAuth "
                   "consent screen is in 'Testing' mode: tokens then last 7 days). Reconnect.")
        return {"ok": False, "detail": msg[:500], "channel_title": "", "channel_id": "",
                "said": f"{type(err).__name__}: {err}"}
    items = resp.get("items", [])
    if not items:
        return {"ok": False, "detail": "Signed in, but this Google account has no YouTube "
                                       "channel. Create one at youtube.com first.",
                "channel_title": "", "channel_id": ""}
    ch = items[0]
    granted = set((credentials_info or {}).get("scopes") or [])
    missing = [s for s in SCOPES[:1] if granted and s not in granted]
    if missing:
        return {"ok": False, "detail": "Upload permission was not granted. Reconnect and tick "
                                       "all permissions.",
                "channel_title": ch["snippet"]["title"], "channel_id": ch["id"]}
    return {"ok": True, "detail": f"Connected to channel “{ch['snippet']['title']}”; "
                                  "upload permission granted.",
            "channel_title": ch["snippet"]["title"], "channel_id": ch["id"]}


def create_playlist(service, title: str, description: str = "") -> str:
    """Create a private playlist and return its id (costs 50 quota units).

    It stays private for public cameras too: it also holds what was uploaded before.
    """
    resp = service.playlists().insert(part="snippet,status", body={
        "snippet": {"title": title[:150], "description": description[:5000]},
        "status": {"privacyStatus": "private"}}).execute()
    return resp["id"]


def playlist_exists(service, playlist_id: str) -> bool:
    resp = service.playlists().list(part="id", id=playlist_id, maxResults=1).execute()
    return bool(resp.get("items"))
