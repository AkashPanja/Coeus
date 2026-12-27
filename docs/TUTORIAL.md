# Coeus, step by step

This takes you from nothing to a running camera wall with a private backup. The steps for installing
are for a Synology NAS with Container Manager. On another machine, use the
[quick start](../README.md#quick-start) and continue at step 2.

Only steps 1 to 3 are needed. Do the rest when you want it, in any order. The pictures show drawn
sample footage.

1. [Install it on a Synology](#1-install-it-on-a-synology)
2. [Create your login](#2-create-your-login)
3. [Choose the recordings and add your cameras](#3-choose-the-recordings-and-add-your-cameras)
4. [Watch live and look back](#4-watch-live-and-look-back)
5. [Draw regions](#5-draw-regions)
6. [Add people and an automation](#6-add-people-and-an-automation)
7. [Back up to YouTube](#7-back-up-to-youtube)
8. [Get an email when a backup fails](#8-get-an-email-when-a-backup-fails)
9. [AI, if you want it](#9-ai-if-you-want-it)
10. [Let others watch](#10-let-others-watch)
11. [Update Coeus](#11-update-coeus)
12. [Common problems](#12-common-problems)

## 1. Install it on a Synology

You need DSM 7.2 or newer with **Container Manager** from the Package Center.

1. **Find your recordings folder.** In File Station, right-click the folder that holds one folder
   per camera (usually `surveillance`), choose Properties and note its Location, for example
   `/volume1/surveillance`. It can be on any volume. Without Surveillance Station, any empty
   folder will do.
2. **Make two folders** in File Station: `docker/coeus` for what Coeus keeps and
   `docker/coeus-app` for the project. Container Manager doesn't create them for you. Note the
   Location of `docker/coeus` as well.
3. In **Container Manager** open **Project** and press **Create**.
4. Enter the project name `coeus`, choose the folder `docker/coeus-app` as the path, and as the
   source choose to create a `docker-compose.yml`. Paste this:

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

5. **Change three things** in it:
   - `TZ`: your [time zone](https://en.wikipedia.org/wiki/List_of_tz_database_time_zones), the
     same one the NAS and the cameras use.
   - `/volume1/surveillance`: the Location of your recordings folder.
   - `/volume1/docker/coeus`: the Location of the data folder.

   Change only the part to the left of `:/recordings:ro` and `:/data`. The `:ro` means read-only:
   Coeus can't change your recordings.
6. Press **Next**, skip the web portal, press **Done** and let it start. The first start downloads the
   image.
7. Open `http://<address of your NAS>:8765` in a browser.

**Already have a container called coeus?** Stop and delete the old container or project first, and
keep its data folder. Point `:/data` at that same folder and your logins, cameras and settings are
still there. If you used a `.env` file, put it in `docker/coeus-app`.

<details>
<summary>The four COEUS_ lines: leave them as they are, or fill them in</summary>

You can leave all four as they are. To set one, replace everything after the colon.

| Line | If left alone | Example of a value |
|---|---|---|
| `COEUS_SECRET_KEY` | Coeus makes its own key and keeps it in the data folder. | A long random text, for example from `openssl rand -hex 32` |
| `COEUS_ADMIN_USER` | You choose a name on the first visit. | `admin` |
| `COEUS_ADMIN_PASSWORD` | You choose a password on the first visit. | A password of 8 characters or more |
| `COEUS_PUBLIC_URL` | Webhooks carry no link to the picture, and emails no link to Coeus. | `http://nas.local:8765`, exactly as you open it |

- Changing the key later signs everyone out.
- The user and password are only used while no login exists. Later changes to them do nothing.
- Compose reads a `$` in a value as the start of a variable. Write `$$` for a real one.

</details>

## 2. Create your login

<img src="images/login.jpg" width="320" alt="The first page: Create your login, with username and password">

The first visit asks for a username and a password. This account is the admin.

Do it straight away. Until a login exists, whoever opens the page first can create it. The page
closes 30 minutes after the start. If it has closed, restart the project in Container Manager and
open it again.

## 3. Choose the recordings and add your cameras

**With Surveillance Station**

1. Open **Backup**. Coeus lists the camera folders it finds.
2. Press **Add this camera** on each one you want. It plays on the wall from then on.
3. If the list is empty or shows the wrong folders, press **Choose the recordings folder** or **Use
   another folder**. Under **Found for you**, press **Use this** on the right one.

![Backup, with the four camera folders and where each one uploads to](images/backup.jpg)

For live view and automations, Coeus also needs the camera's own stream. Open **Cameras**, press
**Edit** and [connect it](#connect-the-cameras-stream).

**Without Surveillance Station**

1. Open **Cameras** and press **Add a camera**.
2. Give it a name and choose **Let Coeus record it**.
3. [Connect its stream](#connect-the-cameras-stream), then press **Save**.

![A new camera: its name, where its recordings come from and how Coeus gets its stream](images/camera.jpg)

Allow 10 to 15 GB per camera and day when Coeus records. It deletes its own recordings after 7 days,
or later if YouTube doesn't have them yet. Change that in **Settings**, **What Coeus records itself**.
Surveillance Station's recordings are never deleted by Coeus.

**Without room for recordings**

Choose **Record, upload and keep no copy here** instead. You need a YouTube account in Coeus first
([step 7](#7-back-up-to-youtube)). Every 3 hours a video goes to YouTube, and Coeus deletes its own
files of that time once YouTube has finished with it.

- Until then the files need some room, up to 50 GB for all these cameras together. **Backup** shows how
  much they use.
- If uploads fall behind you get an email. When the room is full, recording stops until uploads
  work again. Coeus doesn't delete anything that YouTube doesn't have.
- The wall can only play what is still here. For older hours it says "No longer kept here", and you
  watch them on YouTube.
- It takes a steady internet connection: one camera at 4 Mbit/s needs a little more than 4 Mbit/s of
  upload, day and night.

### Connect the camera's stream

**Ask the camera (ONVIF)** is the easy way, and nearly every network camera knows it.

1. In the camera's own app or web page, switch ONVIF on if it is a setting there. Some cameras want an
   account just for ONVIF: Hikvision has it under its integration settings, Tapo calls it the camera
   account.
2. In Coeus enter the camera's IP address and that username and password. Leave the port as it is if you
   don't know it: Coeus also looks on the usual ones.
3. Press **Connect and show a picture**, then **Save**.

Coeus takes the sharpest stream for recording and a smaller one for the wall. If a stream stops
working, it asks the camera again by itself. Give the camera a fixed IP address in your router, so that
Coeus always finds it.

**Type the stream address** is for a camera without ONVIF. It looks like
`rtsp://user:password@192.168.1.20:554/stream1`; the camera's manual or app has the exact one.
**Test the stream** tells you if it works.

**If it doesn't work**, a window says why. **Copy** puts everything that was tried on your clipboard, so
that you can send it to someone who helps. Passwords, keys and logins are left out. The tests for
YouTube, email and AI have the same window, and so has **Details** in the queue.

## 4. Watch live and look back

**Wall** plays all cameras together, on one clock.

- Press **Live** for now, or a day in the calendar for the past.
- Drag the timeline to move through time. Scroll or pinch to zoom.
- The grey bars are recordings. The coloured marks are events. Press one in the list to jump to it.
- Press a camera to make it large. From there you can save a picture, turn on sound or fill the
  screen.
- Play at half speed up to 8 times.

On a phone the timeline sits under the cameras. **Events** has every motion and face with its
picture, and you can filter by camera, kind, person and day.

<img src="images/phone-wall.jpg" width="300" align="top" alt="The wall on a phone"> <img src="images/events.jpg" width="300" align="top" alt="Events on a phone, with filters and pictures">

## 5. Draw regions

A region tells Coeus where to look, so that a passing car doesn't count.

1. Open **Cameras**, press **Edit** on a camera and then **Draw and edit regions**.
2. Drag a box over the place, or tap corner by corner for any other shape. Scroll or pinch to zoom.
3. Give it a name. Draw as many as you like.
4. To leave a place out, like a tree that moves in the wind, set its region to **Ignore**.
5. Press **Save**.

![Two regions on one camera: the doorstep in yellow and ignored plants in dashed red](images/regions.jpg)

Motion and faces are only noticed on a camera that is watched live. Tick **Watch this camera live for
motion and faces** on the camera's page. One camera at a time is the default, because it keeps a small
NAS free. **Settings**, Watching, raises it.

## 6. Add people and an automation

**People first.** Open **People**, enter a name and press **Add photos next**. Add three to ten clear
photos with only that person in them, straight on and slightly turned. If the camera looks down from
above, add some pictures from that camera too. Matching happens on your own machine.

**Then the automation.** This example opens a gate when the bell rings and Coeus knows the person.

1. Open **Automations** and press **New automation**.
2. **When:** choose "Its address is called" for a doorbell, "A person walks into the region", or
   either of them.
3. **Where:** choose the camera and the region. You can draw one from here.
4. **Who:** tick the people.
5. **Call this:** enter the webhook to call when Coeus finds one of them, for example one of Home
   Assistant's.
6. Press **Save**. The page now shows the automation's own address. **Set up the doorbell in Home
   Assistant** on the same page has an example to paste into Home Assistant, so that the bell calls it.
7. **Try it now** runs the check once. **Test the call** only calls the webhook.

![An automation with its own address, its name and when it starts](images/automation.jpg)

When the bell rings, Coeus watches the region for up to 15 seconds. If it sees one of those people it
calls the webhook. If not, it does nothing. Every run is listed with its picture.

> **A photo of a face can fool this.** There is no check that the face is a real one. Use it as a
> convenience, not as a lock, and keep the lock you have.

Anyone who knows an automation's address can start the check, so treat it like a password.

<img src="images/person.jpg" width="300" align="top" alt="A person with their photos"> <img src="images/automations.jpg" width="300" align="top" alt="The list of automations and alerts">

## 7. Back up to YouTube

Every night Coeus joins the day before and uploads it to your own channel. The videos are private
unless you make a camera public, and each camera gets its own private playlist. The wall never needs
them: it plays your own recordings.

You make your own Google Cloud project for this, once.

1. Open [YouTube Data API v3](https://console.cloud.google.com/apis/library/youtube.googleapis.com) in
   the Google Cloud console, create a project and press **Enable**.
2. Open **Google Auth Platform** and press **Get started**. Enter any app name and your email, and
   choose **External**.
3. Under **Audience**, press **Publish app**. While it says "Testing", the sign-in stops working
   after 7 days.
4. Under **Clients**, press **Create client** and choose **Desktop app**. Download the JSON file right
   away: Google shows the whole secret only once.
5. In Coeus open **Backup**, **YouTube**, and add an account. Open the downloaded file in a text
   editor, copy everything and paste it. Press **Next: sign in with Google**.
6. Press **Sign in with Google** and choose the account that owns the channel. Google warns that it
   hasn't verified the app. That is expected, because it is your own app: open Advanced and continue.
   Allow everything it asks.
7. Google then opens a page that doesn't load. That is expected too. Copy its whole address, which
   starts with `http://localhost:1/`, paste it into Coeus and press **Connect and test**.
8. On each camera's page tick **Back up every night to YouTube** and choose the account.

![Adding a YouTube account, with the steps in Google](images/youtube.jpg)

To back up a day now, open **Backup**, press **Days** next to the folder and then **Back up now**.
**Queue** shows how far each video is, what is waiting and what failed. Press **Try again** next to a
video, or **Try all failed again**.

![The queue: two videos in progress with percent and time left, one waiting, one failed](images/queue.jpg)

**Only 360p on YouTube?** That is normal at first. Coeus uploads the picture as your camera recorded it,
and **Queue** shows its size. YouTube plays a low quality until it has made the HD version, which can
take hours for a long video.

**To name the videos your way**, open **Settings**, **Video titles**: something in front, the date
format, and the order of the words. A camera's own page can have its own name and format. The preview
shows the result. If two videos would get the same title, Coeus adds the date or a number at the end.

**To let everyone watch a camera's videos**, for example one that looks at the sky or your garden,
open the camera's page, choose **Everyone** under **Who can watch new uploads** and save. Coeus says
what that means and asks once more. It counts for new uploads, days waiting in the queue included.
Videos already on YouTube stay as they are; change those in YouTube Studio. **Backup** marks public
cameras. If YouTube keeps a video private anyway, **Queue** says so.

Good to know:

- Sound your cameras send as G.711, which video files on the web can't hold, is converted. The
  picture is never re-encoded.
- YouTube takes at most 12 hours per video, so a day becomes two or three parts.
- By default Google gives a project 100 uploads and 10,000 units for everything else a day. What
  doesn't fit waits for the next day. Google's [quota page](https://developers.google.com/youtube/v3/determine_quota_cost)
  has the current numbers.
- Keep the JSON file and the `localhost` address to yourself. They give access to the channel.

## 8. Get an email when a backup fails

Open **Settings**, **Failure emails**, enter your mail server and press **Save and send a test email**.

<img src="images/emails.jpg" width="320" alt="Failure emails: where to send them and the mail server">

Coeus tries an upload 3 times and then writes to you with the video and the reason. It also writes
when a YouTube sign-in stops working, when YouTube rejects a video, and when footage is about to be
deleted before it was backed up. **When a video fails**, in Settings, changes the number of tries, the
wait between them and what happens after the last one.

With Gmail, use `smtp.gmail.com` and an [app password](https://support.google.com/accounts/answer/185833).
Your normal password doesn't work.

## 9. AI, if you want it

Coeus works without it. AI can describe a snapshot in words and give a second opinion on a face.

<img src="images/ai.jpg" width="320" alt="The choice of AI, switched off">

Open **Settings**, **AI**, choose one and press **Save and test the AI**.

- With **OpenAI, Claude, OpenRouter or Grok**, pictures from your cameras are sent to that company, and
  you pay it for the use with your own key.
- With **Ollama**, the pictures stay on your network. It needs a computer that can run a vision model.
- **Questions per hour, at most** keeps the cost in hand.
- Many cloud models refuse to say who a face belongs to. Use the match on the device for that.

## 10. Let others watch

Open **Users** and add one. A **Viewer** watches cameras and events and changes nothing, and you choose
which cameras they see. An **Admin** can change everything.

Coeus speaks plain HTTP, which is common at home behind a router. To reach it from outside, use a VPN or
put it behind a reverse proxy with HTTPS. Don't open the port to the internet.

## 11. Update Coeus

1. Copy the data folder, `docker/coeus`, somewhere safe.
2. In Container Manager open **Project** and select `coeus`.
3. Press **Action**, **Stop**. When it has stopped, press **Action**, **Build**. That downloads the
   newest version and starts it.
4. In Coeus open **Backup**, **System**. The version there is the same as the newest tag on
   [Docker Hub](https://hub.docker.com/r/akashpanja/coeus/tags), next to `latest`.

The database is upgraded on start. Your logins, cameras, people and settings stay.

Coeus looks on Docker Hub once a day and shows in **Settings** and under **Backup**, **System** when a
newer version is out. It doesn't update itself.

**Still the old version, or no version under System?** Your compose text may miss the line
`pull_policy: always`, so the NAS keeps the image it has. Updating under **Image** alone can leave the
old one running too. Name the version instead, which the NAS then has to download:

1. Under **Project**, `coeus`, **Details**, open **YAML Configurations**.
2. In the `image:` line replace `latest` with the newest tag from Docker Hub, seven letters and
   digits, so that it reads `akashpanja/coeus:` followed by the tag.
3. Save, and let it build the project again.

For later updates, put `latest` back and add the line `pull_policy: always` under it, as in
[step 1](#1-install-it-on-a-synology).

To change a path or the time zone later, open **Project**, select `coeus`, then **Details**, **YAML
Configurations**.

## 12. Common problems

| What you see | What to do |
|---|---|
| The project doesn't start and names a folder that doesn't exist | Create that folder in File Station, or correct the path to the left of the colon, and build the project again. |
| "Port is already allocated", or the address is in use | Something else uses 8765. Change the left number only, for example `"8766:8765"`, and open that port in the browser. |
| The page to create a login has closed | Restart the project. It opens for another 30 minutes. |
| No camera folders are found | The path to the left of `:/recordings:ro` must be the folder that holds the camera folders. Then choose it under Backup, Use another folder. |
| Recordings are there, but at the wrong hour | `TZ` isn't the time zone of the NAS and the cameras. Correct it and build the project again. |
| Recordings play, but live doesn't | Live needs the camera's stream. [Connect it](#connect-the-cameras-stream) on the camera's page. |
| ONVIF: the camera refuses the login | Use the camera's ONVIF account, which can differ from the one for its app. After several wrong tries, wait half an hour: many cameras lock the login for a while. |
| ONVIF: nothing answers, or not on this port | Check the camera's IP address, and that ONVIF is switched on in its app. The NAS and the camera must be in the same network. |
| A password or key with a `$` in it doesn't work | Write `$$` for each `$` in the compose text. |
| YouTube asks for a new sign-in every week | Publish the app: Google Auth Platform, Audience, Publish app. Then sign in again in Coeus. |
| Uploads wait until the next day | The daily limit is used up. Coeus goes on by itself. |
| An error is still there after an update | The old version may still be running. Check it under Backup, System, and see [Update Coeus](#11-update-coeus). |
| Videos on YouTube play in 360p only | YouTube is still making the HD version. If it is the same a day later, compare it with the size under Backup, Queue: that is what the camera recorded. |
| "Recording has stopped: no room left" | Uploads didn't keep up. Backup, Queue says why. Fix that, or allow more room in Settings, What Coeus records itself. |
| The wall says "No longer kept here" | That camera keeps no copy. Watch that time on YouTube. |
| An upload failed | Backup, Queue has the reason and lets you try again. |
| A webhook has no link to the picture, or an email no link to Coeus | Set `COEUS_PUBLIC_URL` to the address you open Coeus at. |

Still stuck? The log in Container Manager, under Container, `coeus`, usually says why. The window with an error has a **Copy** button. If you open an
[issue](https://github.com/AkashPanja/Coeus/issues) with it, first take out addresses, names and passwords.
