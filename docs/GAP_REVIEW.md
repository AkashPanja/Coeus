# Gap review before the camera wall and timeline

Checked on 26 December 2026 against commit `26b1fb8`. "Proved" means it was reproduced by
running the code. "Documented" means the source is Google's own page, listed at the end.
Nothing here was tested with a real YouTube account, the NAS or a real camera.

## 1. Gaps that decide the design

### 1.1 Private videos cannot play inside Coeus (documented)

Coeus uploads everything as private and has no other option. YouTube's embedded player
answers a private video with error 100, the same as a deleted one. So the timeline cannot
play today's uploads inside Coeus.

| | Plays inside Coeus | Who can watch |
|---|---|---|
| **Private** (now) | No. Coeus can only open YouTube in a new tab at the right second | The channel's owner and people invited by email, signed in to Google |
| **Unlisted** | Yes | Anyone who has the video's link, with no login. It isn't in search or on the channel |

Two things changed recently in favour of unlisted: since 2 November 2026 Google no longer
forces uploads from unverified API projects to private, so no audit is needed.

*Suggested answer:* keep private as the default, and add a per-camera switch to unlisted that
only an admin can turn on, with this trade-off written next to it. A gate camera and an
indoor camera don't need the same setting. **Owner's decision**, because it is home footage
and `AGENTS.md` currently forbids an unlisted option.

Ruled out: fetching private videos through the server (YouTube's developer
policies forbid downloading or storing copies), and public uploads.

### 1.2 The newest day isn't on YouTube yet

A day is uploaded the night after, so "now" back to about 24 hours is missing, plus the
hours a backlog or YouTube's processing takes. This is the footage people look for most.

*Suggested answer:* play it straight from the Surveillance Station folder, which Coeus can
already read. That keeps no extra copy. Once a part is on YouTube and playable, the timeline
uses YouTube. Every hour on the timeline shows where it comes from: NAS, YouTube, uploading, or
no recording.

### 1.3 Uploaded once doesn't mean safe

Surveillance Station deletes old recordings by its own rules. If the upload queue falls
behind, the source disappears and that footage is lost. Coeus gives no warning. It also never
checks later whether a video still exists on YouTube.

*Suggested answer:* keep Surveillance Station's retention at 14 days or more, warn when a
waiting day gets close to deletion, and check uploaded videos daily (1 quota unit per 50).

### 1.4 A wall of YouTube players has limits (documented)

- Each player must be at least 200 × 200 px; Google recommends 480 × 270.
- Nothing may be drawn on top of a player, so camera names, times and badges sit outside
  the picture.
- Only one player on a page may start by itself.
- Players seek to the nearest keyframe and buffer at different speeds, so they can't be
  frame-exact together.

*Suggested answer:* up to 4 YouTube cameras together, started by one press, kept within about
2 seconds of each other. Footage from the NAS folder has none of these limits, so its wall can
show 9 or 16. How well 4 stay together still has to be measured with real videos.

### 1.5 Live multi-view does not exist

Surveillance Station's monitor view is live. Coeus analyses one camera and shows still
pictures; every other camera needs its RTSP address entered first.

*Suggested answer:* pass the camera streams through to the browser without decoding them
(FR-C7, go2rtc), only while someone is watching. The one-camera limit stays for motion and
face analysis, which is what uses the NAS's processor. Needs the NAS model to size it. Some
browsers can't play H.265, so the wall should use the cameras' H.264 sub-streams.

### 1.6 Mapping clock time to a video

Each upload job stores its segments with start time and length, which is enough to turn
"14:32:10 on Front Door" into a video and an offset. Two bugs made the stored map wrong (2.1
and 2.2). Videos uploaded before those fixes can be off by the length of a skipped file.

*Suggested answer:* one lookup, `camera + time → source, video, offset`, that the timeline,
the wall and events all use, with gaps returned as gaps.

### 1.7 Motion marks will be nearly empty

Only one camera is analysed, so the other cameras would have no motion on the timeline. Events
are also deleted after 30 days, while the videos stay for good.

*Suggested answer:* show recorded / not recorded for every camera and motion where Coeus has it.
Keep the event rows and delete only their pictures after 30 days. Surveillance Station's own
events (`@DetectionEvent`) could fill the rest; that needs a sample folder from the NAS.

### 1.8 "Stream to YouTube" could mean two things

Coeus does a daily upload. It does not live-stream. A YouTube live stream per camera would use
upload bandwidth all day and YouTube only archives streams under 12 hours.

*Suggested answer:* keep the daily upload. If a shorter delay matters, upload twice a day.

### 1.9 Bandwidth

At 11–14 GB per camera per day (REQUIREMENTS §1), each camera needs about 1.0–1.3 Mbps of
upload, all day. Eight cameras need about 10 Mbps. Uploads run one at a time.

*Suggested answer:* show "uploaded per day / recorded per day" on the dashboard and warn when
the queue grows for three days.

## 2. Bugs in what exists

| # | What goes wrong | Evidence | Fix |
|---|---|---|---|
| 2.1 | A damaged file is skipped in the merge but still counted, so every later chapter points to the wrong time | Proved: 36 s video, chapters written for 56 s | Store what was really merged |
| 2.2 | If a camera's resolution or codec changes during a day, the files are still joined. The result has wrong timing or can't be decoded | Proved: 6 s of video became 9 s; H.264 + H.265 did not decode | Start a new part at the change |
| 2.3 | No internet at upload time marks the part failed for good; nobody retries it | Proved | Keep it queued and retry |
| 2.4 | An expired Google sign-in fails every part, one after another, and leaves each merged file (about 6 GB) on the NAS | Proved. Google ends sign-ins after 7 days while the app is in "Testing" | Stop that account, say "reconnect", keep the queue |
| 2.5 | A night when Coeus was off is never archived | Proved from the scheduler: it plans yesterday only and forgets missed runs | Plan every day since the last run |
| 2.6 | Pressing **Merge & upload** on today uploads the morning, and the afternoon is never archived | Proved: 1 of 2 files covered | Refuse a day that isn't over |
| 2.7 | Cancelling a merged part leaves its file on disk | Read in `job_cancel` | Delete it |
| 2.8 | The upload limit is 6 a day, from an old Google quota | Documented: now 100 uploads a day per project. YouTube has a separate, unpublished limit per channel | Default to 100 and keep handling refusals |
| 2.9 | The daily run uses the computer's time zone, not `COEUS_TIMEZONE` | Proved: planned for 01:30 UTC | Pass the time zone |

## 3. Logins and security

Reviewed separately with the owner, because this repository is public.

## 4. Smaller gaps

- Who adds the cameras' names and order on the wall isn't defined. Suggested: saved layouts per
  user, with an admin-made default.
- Exporting or sharing one clip isn't covered, and it is the usual reason to open old
  footage. Suggested: from the NAS folder only; YouTube footage can't be downloaded this way.
- Phone use isn't specified. Suggested: one camera at a time plus the timeline.
- The YouTube player loads from Google, so Google sees who watches and when.
- Google's API rules say data fetched with one person's sign-in may be shown only to that person. Family
  viewers watching through Coeus is a grey area; keep it to the household.

## 5. From folder to YouTube: what works today

Folder → file scan → plan parts under 12 hours → join without re-encoding → resumable upload →
camera's playlist → delete the merged file.

- **Works, tested with sample recordings and a stand-in for YouTube:** scan, folder picker, planning,
  joining, playlists, quota pause, restart recovery. All 82 tests pass and the smoke test passes.
- **Broken:** 2.1 to 2.9.
- **Not checked:** a real Google sign-in, a real upload, how long YouTube takes to process a 12-hour
  video, the Docker build on Synology, real cameras.

## Sources

- Embedded player errors: https://developers.google.com/youtube/iframe_api_reference
- Player rules: https://developers.google.com/youtube/terms/required-minimum-functionality
- Upload policy and quota changes: https://developers.google.com/youtube/data/revision_history
- Quota costs: https://developers.google.com/youtube/data/determine_quota_cost
- Private and unlisted: https://support.google.com/youtube/answer/157177
- API rules on downloads and account data: https://developers.google.com/youtube/terms/developer-policies
- Live stream archives: https://support.google.com/youtube/answer/6247592
- Channel upload limits: https://support.google.com/youtube/answer/10383400
- Sign-in expiry in Testing: https://support.google.com/cloud/answer/15549945
