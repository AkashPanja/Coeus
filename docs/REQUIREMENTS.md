# What Coeus must do

Coeus is a self-hosted surveillance app in one Docker container, for a Synology NAS or any small
Linux machine. It shows and plays all cameras together, backs their recordings up to the owner's
own YouTube channel, notices people, and calls other systems when it recognises someone.

This page is the reference for changes. "Region" is the word the interface uses for an area drawn
on a camera's picture; the database calls it a zone.

## 1. Setup and access

- **First run.** With no users yet, every page leads to one form: username and password. That user
  is the admin. Cameras, YouTube, email and AI are set up later, inside. The form is open for 30
  minutes after a start and closes for good once a user exists. An admin can also be made from
  `COEUS_ADMIN_USER` and `COEUS_ADMIN_PASSWORD`.
- **Roles.** Admins change everything. Viewers see the wall and events and change nothing. An admin
  chooses which cameras each viewer sees, and pictures, recordings and live view follow that.
- **Sessions.** Signed, HTTP-only cookie. Changing a password, or "Log out everywhere", ends the
  user's other sessions. Five wrong passwords from one address lock it for 5 minutes.
- **Forms.** Every POST carries a CSRF token. Only `/api/hooks/*` is exempt; its token is the secret.
- **Upgrades.** A newer version opens an older database and loses nothing (`tests/test_upgrade.py`).

## 2. Cameras and recordings

- A camera is recorded by Surveillance Station, whose folder Coeus only reads, or by Coeus itself
  from an RTSP address. Coeus copies the stream into 10-minute files and keeps them for a set number
  of days.
- Surveillance Station layout: `<camera>/<YYYYMMDD>AM|PM/<camera>-<YYYYMMDD>-<HHMMSS>-<epoch
  ms>-<n>.mp4`. Folders that start with `@`, and folders without such files, are not cameras.
- The library picker finds the folder that holds the camera folders inside the mounted path, and
  never leaves that path.
- ONVIF can fill in a camera's stream addresses. A camera has a main stream and an optional smaller
  one for watching and live view. A picture can be turned by 90, 180 or 270 degrees.

## 3. Wall and timeline

- All cameras a user may see, in a grid; one can be made large. One clock drives all of them.
- Live view is HLS made by ffmpeg, started when someone watches and stopped soon after they leave.
- The timeline shows what was recorded for each camera and where events are. Drag to move, pinch or
  scroll to zoom, jump by 10 seconds or by event, 0.5× to 8×, and pick a day from a calendar.
- Playback always uses the local recordings. YouTube is the backup and is never played here.
- On a phone the picture is on top, and the timeline and controls are within reach of the thumb.

## 4. Backup to YouTube

- Every night at a set time the day before is queued for each camera with backup on. Files are
  joined without re-encoding the picture; sound that MP4 can't hold (G.711 and the like) becomes AAC. YouTube takes at most 12 hours per video, so a day is split at file
  borders into parts of at most 11.9 hours. Gaps are listed in the description, with chapters.
- A file still being written is left alone. A day is complete only when its last file is.
- **Uploads are private.** An admin can make one camera's new uploads public, on a page that says
  what that means. YouTube is always told which, and Coeus reads back what it did. Playlists stay
  private.
- Any number of YouTube accounts, each on its own Google project or sharing one. Every camera with
  backup on names its account. Uploads resume after a break.
- Google counts uploads per project, 100 a day. Waiting for the next day is not a failure.
- **Failures.** An upload is tried 3 times, further apart each time. Then the user gets one email
  with the camera, day, part and reason. A YouTube sign-in that stops working sends one email. So
  does footage that will be deleted soon and is not backed up. The same problem is mailed at most
  once a day. Mail goes out over SMTP; Coeus reads no mail.

## 5. Regions, motion and people

- Several named regions per camera, each a polygon in fractions of the picture as the camera sends
  it, so it fits any resolution. A region is watched or ignored. With none, the whole picture counts.
- The editor fills the screen. Drag a box or tap corners; move, add and remove corners; undo; zoom;
  use it with a finger or a mouse, upright or sideways. It works without a picture too. A region
  reopens exactly where it was saved, and it is the same region that motion and automations use.
- One camera is analysed live by default (`live.max_cameras`). Watching another moves it.
- Motion is background subtraction inside the regions. Faces are found with YuNet and matched with
  SFace against photos the admin adds. People are found with NanoDet, only while something moves in
  a region that an automation watches. All of it runs on the device.
- Events keep a picture, the camera, region, time, and the person if known. They are deleted after a
  set number of days.

## 6. Automations

- **An automation** has a name, a trigger, a camera, a region, allowed people and one thing to call.
  - Trigger: its own secret address is called, or a person walks into the region, or both.
  - People: chosen names, or everyone in People. Nobody chosen means nobody is allowed.
  - Match: on the device; by AI; on the device first and then AI; or both must agree.
  - Calls: a webhook, a Home Assistant action, or a Home Assistant event.
- It looks at the sharpest stream, at faces inside its region only, for up to a set time (15 s). It
  then waits a set time before it can call again.
- `/api/hooks/<token>` takes GET or POST and answers with the outcome as JSON. `?wait=false` answers
  at once. Addresses of the first version, `/api/hooks/gate/<token>`, go on working.
- If its region is deleted, the automation stops and says so. It never falls back to the whole
  picture.
- Every run is listed with trigger, result, person, picture and what the call answered. It can be
  tried from its page, and the call can be tested alone.
- **A photo can fool the face match.** The page says so. It is not a lock.
- **Alerts** are rules for the live camera: event type, camera, region, people, time and days, then
  one or more calls or an AI description. Texts can hold `{person}`, `{camera}`, `{zone}`, `{time}`,
  `{description}`, `{snapshot_url}` and `{event_id}`.

## 7. AI

- Off until an admin picks OpenAI, Claude, OpenRouter, Grok, Ollama, or another service that speaks
  OpenAI's protocol. Each keeps its own key, model and address.
- It describes a picture in a sentence, or names which known person a face is, with a confidence.
- The page says which choices send pictures to a company, and that Ollama keeps them at home.
- A limit per hour caps the number of questions.

## 8. Everywhere

- Every screen works at phone width with a finger, and on a desktop with mouse and keyboard.
- Secrets are never shown in full in pages or logs.
- The recordings mount is read-only. Everything Coeus writes is in its data folder.
- A restart loses no queued backup.
- `/healthz` answers the Docker health check.

## Not there yet

Vehicle detection, a check that a face is a real one, grouping unknown faces, MQTT, config backup,
secrets encrypted on disk, single sign-on.
