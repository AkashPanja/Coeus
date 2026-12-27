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
  from an RTSP address, without re-encoding, into 10-minute files.
- A camera that Coeus records either keeps its recordings here or is **uploaded without a copy**
  (`Camera.upload_only`, off by default), for homes without storage. See section 5.
- Surveillance Station layout: `<camera>/<YYYYMMDD>AM|PM/<camera>-<YYYYMMDD>-<HHMMSS>-<epoch
  ms>-<n>.mp4`. Folders that start with `@`, and folders without such files, are not cameras.
- The library picker finds the folder that holds the camera folders inside the mounted path, and
  never leaves that path.
- A camera has a main stream and an optional smaller one for watching and live view. Each camera gets
  them in one of two ways: **ONVIF**, where Coeus asks the camera with its address and login, or
  typed stream addresses.
- ONVIF works with cameras whose clock is wrong, with either kind of login (WS-Security or HTTP
  digest), on another usual port, with an internal address in the answer, and with only the newer
  media service. The camera is asked again when a stream fails, but not for hours after a refused
  login, because that can lock its account. A saved password only goes to the same address and
  username.
- A picture can be turned by 90, 180 or 270 degrees.

## 3. Wall and timeline

- All cameras a user may see, in a grid; one can be made large. One clock drives all of them.
- Live view is HLS made by ffmpeg, started when someone watches and stopped soon after they leave.
- The timeline shows what was recorded for each camera and where events are. Drag to move, pinch or
  scroll to zoom, jump by 10 seconds or by event, 0.5× to 8×, and pick a day from a calendar.
- Playback plays only what is in the recordings folders and still there. YouTube is the backup and is
  never played here. Where a camera keeps no copy, the wall says "No longer kept here".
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
- **Progress.** The queue shows joining and uploading in percent, each on its own, with the time left,
  without a reload. It shows the size of the recorded picture and says that YouTube plays a low
  quality until its HD version is ready.
- **Tries.** An upload is tried 3 times, 10 minutes apart and longer each time. The number, the wait
  and what happens afterwards (again every few hours, or stop) are settings. One video or all failed
  ones can be tried again by hand.
- **Titles.** A name, a prefix, a date format and an order of words, for all cameras and for each one,
  with a preview. Two videos never get the same title: Coeus adds the date, part or a number when the
  format leaves them equal. Titles keep YouTube's rules: 100 characters, no `<` or `>`.
- **Emails.** After the last try the user gets one email with the camera, day, part and reason. A
  YouTube sign-in that stops working sends one email. So does footage that will be deleted soon and is
  not backed up. The same problem is mailed at most once a day. Mail goes out over SMTP; Coeus reads no mail.

## 5. Deleting, and cameras that keep no copy

- **Coeus deletes only files it recorded itself**, inside its own data folder. The mounted recordings
  are never touched, and neither are videos on YouTube.
- **Old recordings.** By default they go once YouTube has them, and not before 7 days. Settings can
  change the days, delete by age alone, or never delete. Cameras without backup go by age.
- **"Has them"** means that YouTube says it has finished processing the video. A sent file is not
  enough. If YouTube rejects or loses the video, the files stay, the upload is tried again or marked as
  failed, and the owner is told.
- **Without a copy.** A video is uploaded every 3 hours (a setting). With many cameras Coeus makes the
  videos longer by itself, so that all of them stay within 100 uploads a day. The files are deleted as
  soon as YouTube has the video.
- What waits for YouTube may use 50 GB (a setting). Backup shows how much it uses. Coeus writes an email
  when uploads fall behind. When the room is full it stops recording and says so, and never deletes
  footage that isn't uploaded.
- A restart at any point loses no file, and an upload that was cut off carries on where it stopped.

## 6. Regions, motion and people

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

## 7. Automations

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

## 8. AI

- Off until an admin picks OpenAI, Claude, OpenRouter, Grok, Ollama, or another service that speaks
  OpenAI's protocol. Each keeps its own key, model and address.
- It describes a picture in a sentence, or names which known person a face is, with a confidence.
- The page says which choices send pictures to a company, and that Ollama keeps them at home.
- A limit per hour caps the number of questions.

## 9. Everywhere

- Every screen works at phone width with a finger, and on a desktop with mouse and keyboard.
- Secrets are never shown in full in pages or logs.
- **Errors can be copied.** Tests of a camera, a stream, YouTube, email, AI and Home Assistant, and
  failed uploads, open a window with the reason and a text to copy: the version, what was tried step
  by step, and what the other side said. Passwords, keys, tokens and logins are taken out. Copying
  works over plain HTTP and on a phone.
- The recordings mount is read-only. Everything Coeus writes is in its data folder.
- A restart loses no queued backup.
- Settings and Backup, System show the running version. Once a day Coeus looks on Docker Hub for a
  newer one and says so in both places. It sends nothing about the installation, never updates
  itself, and the look can be switched off.
- `/healthz` answers the Docker health check.

## Not there yet

Vehicle detection, a check that a face is a real one, grouping unknown faces, MQTT, config backup,
secrets encrypted on disk, single sign-on.
