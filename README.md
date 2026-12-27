<h1 align="center">Coeus</h1>

<p align="center">
  Watch your home cameras in one place, on your own hardware,<br>
  with a private backup of every day on your own YouTube channel.
</p>

<p align="center">
  <a href="docs/TUTORIAL.md"><b>Step by step tutorial</b></a> ·
  <a href="#quick-start">Quick start</a> ·
  <a href="https://hub.docker.com/r/akashpanja/coeus">Docker Hub</a> ·
  <a href="LICENSE">MIT licence</a>
</p>

![The camera wall: four cameras playing the same moment, with a calendar, a list of events and a timeline](docs/images/wall.jpg)

Coeus is for people who already have cameras and a Synology NAS, or any small Linux machine that
runs Docker. It plays what Surveillance Station records, or records the cameras itself. It is
free, and there is no subscription.

The pictures on this page show drawn sample footage.

## What it does

<table>
<tr>
<td width="280"><img src="docs/images/phone-wall.jpg" width="260" alt="The wall on a phone"></td>
<td>

- **Wall and timeline.** All cameras together, live or at any moment of the past, on one clock.
  Made for a phone as much as for a desk.
- **Backup to your own YouTube.** Every night the day before is joined into long videos, one set
  per camera, without losing quality, and uploaded to your channel as private.
  A camera can be made public instead, after a warning.
- **Works with or without Surveillance Station.** Coeus only reads its folders, or records
  cameras itself. It finds a camera's streams over ONVIF, or takes an RTSP address.
- **No storage? Upload only.** Coeus can record a camera, upload it every few hours and delete its own
  files once YouTube has the video.
- **Your rules.** How often a failed upload is tried, when Coeus's own old recordings go and how the
  videos are named. The queue shows live how far each one is.
- **Events and people.** Motion and faces in the regions you draw, matched on the device.
- **Automations.** A doorbell calls an address, Coeus looks at the camera, and if it knows the
  person in the region it calls your webhook or Home Assistant.
- **Emails when a backup fails**, and before unsaved footage is about to be deleted.
- **AI if you want it:** OpenAI, Claude, OpenRouter, Grok, or Ollama on your own machine. Off
  until you choose one.
- **Users.** Viewers see only the cameras you choose and change nothing.

</td>
</tr>
</table>

## Quick start

On a Synology, follow the [tutorial](docs/TUTORIAL.md): it does all of this with the mouse in
Container Manager.

Anywhere else you need Docker with Compose. Make a folder, save this in it as `docker-compose.yml`
and change the time zone and the two paths on the left of the colons:

```yaml
services:
  coeus:
    image: akashpanja/coeus:latest
    pull_policy: always
    container_name: coeus
    restart: unless-stopped
    ports:
      - "8765:8765"
    environment:
      TZ: Europe/Berlin
      COEUS_SECRET_KEY: ${COEUS_SECRET_KEY:-}
      COEUS_ADMIN_USER: ${COEUS_ADMIN_USER:-admin}
      COEUS_ADMIN_PASSWORD: ${COEUS_ADMIN_PASSWORD:-}
      COEUS_PUBLIC_URL: ${COEUS_PUBLIC_URL:-}
    volumes:
      - /volume1/surveillance:/recordings:ro
      - /volume1/docker/coeus:/data
```

```bash
docker compose up -d
```

Open `http://<address of the machine>:8765` and create your login. That account is the admin. Do
this straight away: until a login exists, whoever opens the page first can create it. The page
closes after 30 minutes; restart the container to open it again.

The image runs on Intel and AMD (amd64) and on ARM (arm64).

**Next:** [add your cameras](docs/TUTORIAL.md#3-choose-the-recordings-and-add-your-cameras),
[back up to YouTube](docs/TUTORIAL.md#7-back-up-to-youtube) and
[get an email when something fails](docs/TUTORIAL.md#8-get-an-email-when-a-backup-fails).

## Updating

Back up the data folder first. The database is upgraded on start and nothing in it is lost.

- **Synology:** in Container Manager open Project, select `coeus`, then Action, Stop, and Action, Build.
  Updating under Image alone can leave the old version running. [All steps](docs/TUTORIAL.md#11-update-coeus)
- **Anywhere else:** `docker compose pull`, then `docker compose up -d`.

Backup, System in Coeus shows the version that is running. It is the same as its tag on
[Docker Hub](https://hub.docker.com/r/akashpanja/coeus/tags). Coeus looks there once a day and tells you
when a newer one is out; Settings, Newer versions, turns that off.

## Build it from source

```bash
git clone https://github.com/AkashPanja/Coeus.git coeus
cd coeus
cp .env.example .env
```

Open `.env` and set `TZ` to your time zone and `RECORDINGS_PATH` to the folder that holds your
camera folders. Then start it:

```bash
docker compose up -d --build
```

To update, back up the data folder, then `git pull` and `docker compose up -d --build`.

<details>
<summary>Updating a copy from before 27 December 2026</summary>

The history of this repository was rewritten that
day, so `git pull` fails in an older copy. Start from a fresh one:

1. Back up the data folder (`/volume1/docker/coeus` by default).
2. Move the old folder aside and clone or download Coeus again. Put your old `.env` in the new folder.
3. Add `TZ=` with your time zone to `.env`. It used to be fixed in `docker-compose.yml`.
4. If you changed folders or the port in the old `docker-compose.yml`, put them in `.env` instead:
   `RECORDINGS_PATH`, `DATA_PATH` and `PORT`.
5. Set `COEUS_PUBLIC_URL` in `.env` to the address you open Coeus at. The old `docker-compose.yml`
   filled one in; now it is empty unless you set it, and links to pictures in emails and webhooks need it.
6. `docker compose up -d --build`. Your logins, cameras, people and settings are still there.

</details>

## What it costs to run

Joining and uploading a day copies the video as it is and hardly uses the processor. Watching a
camera live does: Coeus checks a few pictures a second for motion, and looks for people and faces
only when something moves. One camera is watched live by default, which suits a small NAS. Change
it under Settings, Watching. Give Coeus the camera's smaller stream to make it cheaper.

On a desktop processor one look for people takes about 35 ms, and one for faces about 25 ms. A
small NAS is several times slower.

Joining needs free space for one part, about 6 GB for 12 hours of a typical camera. If Coeus
records the cameras itself, allow 10 to 15 GB per camera and day.

## Keep it safe

Coeus speaks plain HTTP. At home behind your router that is common; to reach it from outside, use
a VPN or put it behind a reverse proxy with HTTPS. Don't open the port to the internet.

## Develop

```bash
python -m venv .venv && . .venv/bin/activate
pip install -r requirements-dev.txt        # also needs ffmpeg
pytest -q
python scripts/make_sample_recordings.py ./sample-volume
COEUS_DATA_DIR=./data COEUS_RECORDINGS_DIR=./sample-volume uvicorn coeus.main:create_app --factory --port 8765
```

The sample recordings are drawn, so you can try everything without a camera.
[AGENTS.md](AGENTS.md) has the code map and the rules for changes,
[docs/REQUIREMENTS.md](docs/REQUIREMENTS.md) says what the app must do, and
[docs/TESTING.md](docs/TESTING.md) how to check it.

GitHub builds the Docker image and starts it on every push to the main branch, except when only
the README, AGENTS.md or `docs/` changed. To have it uploaded
to your own Docker Hub account as `<username>/coeus`, add the repository secrets
`DOCKERHUB_USERNAME` and `DOCKERHUB_TOKEN` (an access token that can read and write).

## What it uses

FastAPI, SQLite, OpenCV and ffmpeg. The models for faces (YuNet, SFace) and people (NanoDet) come
from the OpenCV Zoo. [hls.js](coeus/web/static/vendor/hls.LICENSE) plays live video and
[Archivo](coeus/web/static/fonts/archivo.LICENSE) is the typeface.

## Licence

Coeus is free to use, change and share under the [MIT licence](LICENSE). The few parts made by
others keep their own licence, listed in [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
