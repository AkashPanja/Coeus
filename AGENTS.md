# Coeus: notes for coding agents

Coeus is a self-hosted surveillance app: camera wall and timeline, nightly backup to the owner's
YouTube, and automations that recognise people. Python 3.12, FastAPI, Jinja templates, plain
JavaScript, SQLite, OpenCV, ffmpeg. No build step for the front end.

Read first: `docs/REQUIREMENTS.md` (what it must do) and `docs/TESTING.md` (how to check it).

## Setup

You need Python 3.12 or newer, and **ffmpeg and ffprobe** on PATH.

```bash
git clone https://github.com/AkashPanja/Coeus.git && cd Coeus
python -m venv .venv
. .venv/bin/activate             # Windows: .venv\Scripts\activate
pip install -r requirements-dev.txt
```

## Commands

| What | Command |
|---|---|
| Tests | `pytest -q` (all should pass; many need ffmpeg) |
| Drawn sample recordings | `python scripts/make_sample_recordings.py ./sample-volume` |
| Run it | `COEUS_DATA_DIR=./data COEUS_RECORDINGS_DIR=./sample-volume uvicorn coeus.main:create_app --factory --port 8765` |
| Check a running one | `scripts/smoke_test.sh http://localhost:8765 [address-token]` |
| Docker image | `docker compose build` (needs `.env`, see `.env.example`) |

The first visit creates the admin. `COEUS_DISABLE_WORKERS=true` turns off the scheduler, the
recorder and the live camera.

## Layout

| Path | What |
|---|---|
| `coeus/main.py` | App factory, startup, error pages |
| `coeus/models.py`, `coeus/db.py` | Tables; `db.py` adds missing columns to older databases |
| `coeus/settings_store.py` | Settings kept in the database, with defaults |
| `coeus/recordings/` | Surveillance Station folders (`synology.py`), folder picker (`library.py`), clips for the timeline (`clips.py`), join that copies the video and converts sound MP4 can't hold (`merge.py`) |
| `coeus/recorder.py`, `coeus/live.py` | Record cameras without Surveillance Station; HLS live view |
| `coeus/jobs/archive.py`, `coeus/youtube/uploader.py` | Backup queue, quota per Google project, retries, progress; sign-in and upload |
| `coeus/jobs/keep.py` | Deleting Coeus's own recordings, asking YouTube whether it has a video, cameras without a local copy |
| `coeus/youtube/names.py`, `coeus/updates.py` | Video titles; the daily look for a newer version |
| `coeus/notify.py` | Failure emails |
| `coeus/vision/` | Motion, regions, faces (YuNet, SFace), people (NanoDet), live monitor, one picture from a stream (`stream.py`) |
| `coeus/vision/onvif.py`, `coeus/feeds.py` | Asking a camera for its streams; cameras that take their addresses from it, and asking again |
| `coeus/report.py` | The text of the error window that people copy, with secrets taken out |
| `coeus/automations.py` | One run: watch the region, find who it is, decide, call |
| `coeus/actions/engine.py` | Alerts, webhook and Home Assistant calls |
| `coeus/llm/providers.py` | AI providers; `CATALOG` lists them |
| `coeus/web/` | Routes by area (`routes_wall.py`, `routes_regions.py`, `routes_automations.py`, `routes_youtube.py`, `routes_setup.py`, the rest in `routes.py`), templates |
| `coeus/web/static/` | `wall.js` (one clock drives all tiles), `regions.js` (region editor), `actions.js`, `app.js`, `style.css` |
| `tests/` | pytest; `conftest.py` builds fake camera folders; `onvif_camera.py` is a pretend ONVIF camera; `fixtures/first_version.sql` is an old database |

## Rules for changes

* Run `pytest -q` before committing. Add tests next to the feature you change.
* A changed table must still open an older database: `tests/test_upgrade.py`.
* Never write to the recordings mount. It is read-only in production.
* Only `keep._delete_own` deletes recordings, and only files Coeus made in its own data folder. A file
  that waits for YouTube goes only when its job is `confirmed == "yes"`. Nothing deletes videos on
  YouTube.
* Uploads are **private** unless an admin confirmed "public" for that camera (`Camera.yt_public`, set
  only by `/cameras/{id}/public`). Anything missing, unknown or shared with a private camera is
  private. Always send YouTube a visibility: without one it makes a video public.
* One camera is analysed live by default (`live.max_cameras`). Keep it that way.
* Every POST needs the CSRF token. Only `/api/hooks/*` is exempt, because its token is the secret.
* Secrets must never appear in full in pages or logs. A text that people copy goes through
  `report.build` with `report.known_secrets`; add new kinds of secrets there.
* An automation whose region is gone, or that allows nobody, must not call anything.
* Say "region" in the interface; the tables and code say zone.
* Check every changed screen at 390 px with a finger and at desktop size.
* No real names, addresses, footage or faces in the repository. Sample data is made up or drawn.

## graphify

This project has a knowledge graph at graphify-out/ with god nodes, community structure, and cross-file relationships.

When the user types `/graphify`, use the installed graphify skill or instructions before doing anything else.

Rules:
- `graphify-out/` is not committed. Build it once per clone: `uv tool install graphifyy`, then `graphify update .` (seconds, offline).
- When graphify-out/graph.json exists, use the graph before your first grep, search or source-file read for a codebase question, and put this rule in every subagent prompt that explores code. For a precise structural lookup, run a terse `file:line` command — `graphify def NAME`, `graphify callers NAME` / `graphify callees NAME` (add `--depth 3` for callers of callers), `graphify chain FROM TO`, `graphify importers FILE`, `graphify tests NAME`, or `graphify outline FILE`; `callers` already cross-checks with rg, so do not grep again to confirm. Use `graphify query "<question>"` for a broad question about how a feature spans files. Read raw files only for the lines these commands point to. Use `graphify path "<A>" "<B>"` for relationships and `graphify explain "<concept>"` for focused concepts. When the answer is under a Markdown heading, `graphify section "<heading>"` prints that section's text, so the .md need not be opened. These return a scoped subgraph, usually much smaller than GRAPH_REPORT.md or raw grep output.
- Dirty graphify-out/ files are expected after hooks or incremental updates; dirty graph files are not a reason to skip graphify. Only skip graphify if the task is about stale or incorrect graph output, or the user explicitly says not to use it.
- If graphify-out/wiki/index.md exists, use it for broad navigation instead of raw source browsing.
- Read graphify-out/GRAPH_REPORT.md only for broad architecture review or when query/path/explain do not surface enough context.
- After modifying code, run `graphify update .` to keep the graph current (AST-only, no API cost).
- A committed graphify-out/graph.json is rewritten whole on every build, so a large diff to it in a pull request is expected. Do not flag it as churn or suggest skipping the graph rebuild or its hooks.

# graphify
- **graphify** (`.claude/skills/graphify/SKILL.md`) - any input to knowledge graph. Trigger: `/graphify`
When the user types `/graphify`, use the installed graphify skill or instructions before doing anything else.
