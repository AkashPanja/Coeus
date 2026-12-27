# Coeus

Watch your home cameras in one place, on your own hardware. Coeus runs in Docker on a Synology
NAS or any small Linux machine.

- **Wall and timeline.** All cameras together, live or at any moment of the past, on one clock.
  Made for a phone as much as for a desk.
- **Backup to your own YouTube.** Every night the day before is joined into one long video per
  camera, without losing quality, and uploaded to your channel as private.
- **Works with or without Surveillance Station.** Coeus reads the folders Surveillance Station
  records into, or records RTSP cameras itself.
- **Events and people.** Motion and faces in the regions you draw, matched on the device.
- **Automations.** A doorbell calls an address, Coeus looks at the camera, and if it knows the
  person in the region it calls your webhook or Home Assistant.
- **Emails when a backup fails**, and before unsaved footage is about to be deleted.
- **AI if you want it:** OpenAI, Claude, OpenRouter, Grok, or Ollama on your own machine. Off
  until you choose one.

## Install

You need Docker with Compose.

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

Open `http://<address of the machine>:8765` and create your login. That account is the admin.
Do this straight away: until a login exists, whoever opens the page first can create it. The page
closes after 30 minutes; restart the container to open it again.

**On a Synology**, copy the folder to the NAS, edit `.env`, then in Container Manager choose
Project, Create, pick the folder and build.

**Updating:** back up the data folder, then `git pull` and `docker compose up -d --build`. The
database is upgraded on start and nothing in it is lost.

**Updating a copy from before 27 December 2026:** the history of this repository was rewritten that
day, so `git pull` fails in an older copy. Start from a fresh one:

1. Back up the data folder (`/volume1/docker/coeus` by default).
2. Move the old folder aside and clone or download Coeus again. Put your old `.env` in the new folder.
3. Add `TZ=` with your time zone to `.env`. It used to be fixed in `docker-compose.yml`.
4. If you changed folders or the port in the old `docker-compose.yml`, put them in `.env` instead:
   `RECORDINGS_PATH`, `DATA_PATH` and `PORT`.
5. Set `COEUS_PUBLIC_URL` in `.env` to the address you open Coeus at. The old `docker-compose.yml`
   filled one in; now it is empty unless you set it, and links to pictures in emails and webhooks need it.
6. `docker compose up -d --build`. Your logins, cameras, people and settings are still there.

## Set it up

Everything below is done in the browser, in any order, whenever you want it.

**Cameras.** Under Backup, Coeus lists the camera folders it finds. Add the ones you want. For a
camera without Surveillance Station, choose Cameras, Add a camera, enter its RTSP address and
pick "Let Coeus record it". If you don't know the address, Coeus can ask the camera over ONVIF.
Live view needs the RTSP address too.

**Regions.** Open a camera and draw where Coeus should look: drag a box, or tap corner by corner.
Pinch or scroll to zoom. A region can also be set to be ignored, like a tree or a road.

**YouTube.** Under Backup, YouTube, add an account. You make your own Google Cloud project once,
and the page takes you through it. Videos are always private, one playlist per camera.

- YouTube takes at most 12 hours per video, so a day becomes two or three parts.
- Google allows 100 uploads a day per project. What doesn't fit waits for the next day.
- While your Google project is in "Testing" mode, its sign-in expires after 7 days. Publish the
  app in the Google console to avoid that.

**Failure emails.** Settings, Failure emails. Coeus tries an upload 3 times and then writes to
you with the video and the reason. It also writes when a YouTube sign-in stops working. With
Gmail, use an app password.

**People.** Add three to ten clear photos of each person.

**Users.** Viewers watch cameras and events and change nothing. You choose which cameras each
one sees.

**AI.** Optional, for describing a snapshot or as a second opinion on a face. With OpenAI, Claude,
OpenRouter or Grok, pictures from your cameras are sent to that company, and you pay for the use.
With Ollama they stay on your network. Many cloud models refuse to say who a face belongs to, so
use the match on the device for that.

## Doorbell example

1. In Coeus choose Automations, New automation. Pick "Its address is called", the camera, the
   region in front of the door and the people. Save.
2. Copy its address, and paste the Home Assistant example from the same page into your
   configuration. The bell then calls Coeus.
3. Under "Call this", enter the address of a Home Assistant webhook that opens the gate.

When the bell rings, Coeus watches the region for up to 15 seconds. If it sees one of those
people, it calls the webhook. If not, it does nothing. Every run is listed with its picture.

> **A photo of a face can fool this.** There is no check that the face is a real one. Use it as a
> convenience, not as a lock, and keep the lock you have.

Anyone who knows an automation's address can start the check, so treat it like a password.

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

GitHub builds the Docker image and starts it on every push to the main branch. To have it uploaded
to your own Docker Hub account as `<username>/coeus`, add the repository secrets
`DOCKERHUB_USERNAME` and `DOCKERHUB_TOKEN` (an access token that can read and write).

## What it uses

FastAPI, SQLite, OpenCV and ffmpeg. The models for faces (YuNet, SFace) and people (NanoDet) come
from the OpenCV Zoo. [hls.js](coeus/web/static/vendor/hls.LICENSE) plays live video and
[Archivo](coeus/web/static/fonts/archivo.LICENSE) is the typeface.

## Licence

Coeus is free to use, change and share under the [MIT licence](LICENSE). The few parts made by
others keep their own licence, listed in [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
