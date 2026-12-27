# Checking Coeus

Part A runs on any computer. Part B needs your own cameras, NAS and accounts. Setup commands are in
[AGENTS.md](../AGENTS.md).

## Part A: anywhere

### A1. Automatic tests

`pytest -q` passes with nothing skipped, as long as ffmpeg is installed.

### A2. Run it with drawn recordings

```bash
python scripts/make_sample_recordings.py ./sample-volume
COEUS_DATA_DIR=./data COEUS_RECORDINGS_DIR=./sample-volume uvicorn coeus.main:create_app --factory --port 8765
scripts/smoke_test.sh http://localhost:8765
```

The last line says `5 passed, 0 failed`.

### A3. Go through it, at desktop size and at 390 px

| Where | Do | Expect |
|---|---|---|
| First run | Open the page, create a login | You are in, as admin. `/setup` no longer opens |
| Users | Add a viewer who sees one camera; log in as them | Only that camera, no settings |
| Backup | Choose the recordings folder, add the cameras | Each camera folder can be added, with or without YouTube |
| Wall | Drag the timeline, press play, change speed, pick another day | All cameras move together; the clock matches |
| Wall | Tap a camera | It gets large; the others stay in reach |
| Regions | Drag a box; tap a second region corner by corner; move a corner; zoom; save; reopen | Both are where you left them |
| Regions | Turn the phone, or press "Fill the screen" | The picture fills the screen and the regions stay in place |
| Regions | Open a camera without a stream or recordings | It says there is no picture, and you can still draw |
| Automations | Make one, drawing a new region from inside it | The new region is chosen when you come back |
| Automations | Call its address with a wrong token; make a new address | 404; the old address stops working |
| Automations | Delete its region | It says it stopped and asks for another region |
| People | Upload a photo with no face, or with two | It says what is wrong with it |
| Camera | Press "Connect and show a picture" with a wrong address | A window says why; Copy works; the text has no password |
| Queue | Back up a day | Joining, then uploading, move in percent without a reload |
| Settings, Video titles | Take `{date}` out of the order of words | The preview adds something, so that titles stay unique |
| Camera | Choose "Record, upload and keep no copy here" without a YouTube account | It asks for an account |
| Settings | Enter a key, save, reload | The key is masked |
| Events | Choose a kind, a camera, a day | The list narrows; "Every camera" brings all back |
| Wall | From live: Pause, Live, Back 10 seconds | The picture freezes, carries on, then the newest recording plays |
| Settings, emails | Save and send a test, with a wrong password | It shows the mail server's answer |

## Part B: at home

1. **Docker.** Follow the README on the NAS. The build passes and the container is healthy.
2. **Recordings.** Every real camera folder is found. The wall plays yesterday at the right time of
   day. If it is off by hours, `TZ` is wrong.
3. **Live.** Enter the camera's address and login under "Ask the camera (ONVIF)", press "Connect and show
   a picture", save, open the wall and press Live. Try a typed stream address too.
4. **YouTube.** Connect an account and back up one past day of one camera. The video is private, in
   its camera's playlist, and its chapters match the clock. Back up the next day: same playlist. It has the camera's sound.
   Make a camera that shows nothing private public and back up a day: the video is public, **Queue**
   says Public, and the playlist stays private.
   **Without a copy.** Let Coeus record one camera with "Record, upload and keep no copy here" for a
   few hours. The video is on YouTube, its files in the data folder are gone only after **Queue** says
   "Backed up", and Surveillance Station's folder is unchanged. Unplug the internet for an hour: the
   recording goes on and uploads later.
5. **Emails.** Enter your mail server and send a test email.
6. **Automation.** Point it at a light first. Ring the bell in front of the camera: the light comes
   on, and the run shows your name. Let someone who isn't allowed try: nothing happens. Hold up a
   photo of yourself, and see that it can work.
7. **AI.** Pick a provider, enter your key, press Save and test the AI.
8. **Load.** Watch the processor while the live camera sees movement. If it is too much, set the
   smaller stream or fewer pictures per second.

## Report

Date, commit, machine. Then for each step: passed, failed or skipped, and for a failure what you
did, what you expected, what you got, and the log lines.
