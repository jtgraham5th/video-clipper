# Video Clipper

A two-hour show contains a handful of moments worth a one-minute clip. Finding them by scrubbing the transcript takes hours, and two people will not pick the same moments. This project runs that pass the same way every time: it ingests a YouTube transcript, scores candidate moments, and stops for a person to approve the short list before anything is cut.

It was built for a YouTube Shorts channel. The pattern is broader than that. Any long transcript, interview, or recorded update can be turned into a short list of standalone moments, with a person still deciding what is accurate and what gets published.

## What happens, in order

1. **Source.** A YouTube URL is the only input. The previous top-five list is filed in `archive/` so a new show does not overwrite it.
2. **Transcript.** English captions are downloaded and rewritten as `transcript.txt`, with a timestamp on every line. That file stays on the machine that runs the job.
3. **Split.** An archivist agent divides the transcript into four or five batches of roughly 25–35 minutes, cut at topic changes. The result is `batches.json`.
4. **Extract.** An editor agent reads each batch and proposes seven candidate clips: five short ones (about 30–90 seconds) and two longer ones (about 90–180 seconds). Each candidate has a time range, an opening line, a closing line, and a one-line on-screen caption.
5. **Rank.** A ranker reads every candidate and keeps five. It prefers a moment that stands alone, opens on a clear point, and ends on a complete thought. It also drafts a short description and a discussion question. The result is `top_5_manifest.txt`.
6. **Human review.** This is the required stop. The Clipper desk lets a person read each candidate in context (text left, YouTube range preview right), swap one out, create or edit a **custom clip** (max 3 minutes), and confirm the five before any video is cut. Nothing publishes itself.
7. **Cut / Download.** Approved ranges are sliced into local MP4s under `clips/raw/`. The Clipper stepper ends here: **Start → Review → Confirm → Download**. Download cards show the preview beside Title (overlay), Description, and Comment from the top-five manifest.
8. **Finish outside the desk.** Vertical Shorts (Brand Kit, CapCut, etc.) are produced from those raw cuts on this machine. Opus remains available only as a dormant CLI path (`orchestrate --from opus`), not in the desk UI.
9. **Post.** The desk **Post** view uploads a selected finished local video as a YouTube Short, sets a custom thumbnail from the 1.0s frame after processing, can post the discussion comment, and can archive the local file after a successful upload.

Checks reject a batch that is missing clips, a top-five list that is not five items, and timestamps that are not in the transcript. A failed check is sent back to the agent to repair. It is not accepted.

## Desk views

Open [http://127.0.0.1:8765/](http://127.0.0.1:8765/) after starting `desk`.

- **Clipper** — run the pipeline through Download, review the top five, replace unchecked clips, and inspect publish copy next to each download preview. During Review, **Custom clip** opens a range editor (drag handles + preview, max 3 minutes); Save writes Hook / Payoff / Overlay into a **Custom Clip** candidate section. **Edit clip** on a candidate card reopens the same modal to shorten or lengthen that range.
- **Post** — choose a folder of finished clips (native macOS folder dialog), match each file to `top_5_manifest.txt` by clip id in the filename or by most overlay/title words, preview, edit title/description, upload as a Short, post the comment, then optionally **Archive** the local file. Status beside each button shows posting / success / failure.
- **Archive / Broll / Transcript** — browse archived top-five cards, shot lists, and the working transcript.

### Post / Shorts rules

YouTube has no separate Shorts upload API. A file becomes a Short when it is **square or vertical** and **≤ 3 minutes**. The desk:

1. Probes the file with `ffprobe` or `ffmpeg` before upload and rejects landscape or over-long files.
2. Uploads as public, not made for kids.
3. Adds `#Shorts` to the title and description when missing.
4. Waits until YouTube processing succeeds, then sets a custom thumbnail from the **1.0s** frame (`.post_thumbs/`, gitignored).
5. Returns a `https://www.youtube.com/shorts/...` URL.
6. Seeds Title from **Top-of-Screen Context Overlay**, Description, and Comment Question from the manifest when a match is found.
7. **Archive** moves the posted local file into an `Archive` folder next to the Post directory.

If Connect YouTube fails with `invalid_grant`, delete `.youtube_token.json` and connect again. Testing-mode OAuth refresh tokens expire after about seven days.

Pinning a comment still happens in YouTube Studio if you want it pinned.

## One example

The worked run in this repository is a Roland Martin broadcast from November 25, 2026. One batch covered Essence Fest leaving New Orleans. The raw transcript in that window starts like this:

```text
[00:21:33] Essence Fest, which started in New Orleans, will no longer be there.
[00:21:36] The 2026 version was the last year.
[00:22:14] At the same time, I've always said that here in the city of New Orleans,
           we will continue to have a black cultural fest on Fourth of July weekend.
```

The ranker kept that moment as a short clip. The approved card looks like this:

- **Range:** 00:21:18 to 00:22:16 (about 58 seconds)
- **On-screen line:** Why New Orleans is panicking over Essence Fest exit
- **Opening:** "Essence Fest, which started in New Orleans, will no longer be there."
- **Close:** "…we will continue to have a black cultural fest on Fourth of July weekend."
- **Draft description:** Essence Festival is walking away from the city where it started, sparking panic over lost tourism revenue and a flagship Black cultural event abandoning its roots.

The full card, including the description and the comment question, is in `top_5_manifest.txt` under Clip 1.2. Earlier shows, reduced to the same kind of card, are in `archive/`.

## What stays on the machine that runs it

Secrets and local media stay off git:

| Item | Purpose |
| --- | --- |
| `CURSOR_API_KEY` (shell) | Ranking agents. Create one at [cursor.com/dashboard/integrations](https://cursor.com/dashboard/integrations). |
| `OPUSCLIP_API_KEY` (shell, optional) | Only for dormant `orchestrate --from opus`. |
| `client_secret.json` (gitignored) | Google OAuth Desktop client for YouTube uploads. Override path with `YOUTUBE_CLIENT_SECRETS`. |
| `.youtube_token.json` (gitignored) | OAuth refresh token after **Connect YouTube**. |
| `.post_dir` (gitignored) | Last Post folder path. |
| `.post_thumbs/` (gitignored) | Extracted Shorts thumbnail JPEGs. |
| `transcript.txt`, captions, MP4s | Stay local. |

### YouTube OAuth setup

1. Enable **YouTube Data API v3** in Google Cloud.
2. Create an OAuth **Desktop** client and save it as `client_secret.json` in the project root.
3. Add the Shorts channel Google account as an OAuth **test user** while the app is in Testing.
4. In **Post → Connect YouTube**, sign in as that channel account (not only the Cloud project owner, if they differ).

GitHub keeps the code, tests, batch plan, candidate list, and approved top-five cards — not OAuth secrets or finished video.

## Run it

Python 3.11 or newer, plus [ffmpeg](https://ffmpeg.org/) (used to cut clips and to verify Shorts eligibility) and [yt-dlp](https://github.com/yt-dlp/yt-dlp) on your `PATH`.

```bash
python3 -m venv venv
source venv/bin/activate
pip install -e ".[dev]"
pip install yt-dlp
export CURSOR_API_KEY="your-key"
export OPUSCLIP_API_KEY="your-key"   # optional; only for --from opus
```

Google API client libraries install with the package (`google-api-python-client`, `google-auth-oauthlib`, `google-auth-httplib2`).

Open the desk:

```bash
desk
```

Then go to [http://127.0.0.1:8765/](http://127.0.0.1:8765/). Use **Clipper** through Download, finish vertical Shorts locally, then **Post** to upload and comment.

Or run the pipeline from the command line. A full run stops after the top five are chosen and the clips are cut:

```bash
orchestrate "https://www.youtube.com/watch?v=VIDEO_ID"
```

Useful partial runs:

```bash
orchestrate "URL" --through ranker    # stop before B-roll and the cut
orchestrate "URL" --from ranker       # re-rank the candidates already on disk
orchestrate "URL" --from opus         # dormant caption-finish path; needs OPUSCLIP_API_KEY
orchestrate "URL" --dry-run           # print the steps and exit
pytest
```

Start `desk` from the same activated environment where `CURSOR_API_KEY` was exported.
