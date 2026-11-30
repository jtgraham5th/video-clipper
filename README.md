# Video Clipper

A two-hour show contains a handful of moments worth a one-minute clip. Finding them by scrubbing the transcript takes hours, and two people will not pick the same moments. This project runs that pass the same way every time: it ingests a YouTube transcript, scores candidate moments, and stops for a person to approve the short list before anything is cut.

It was built for a YouTube Shorts channel. The pattern is broader than that. Any long transcript, interview, or recorded update can be turned into a short list of standalone moments, with a person still deciding what is accurate and what gets published.

## What happens, in order

1. **Source.** A YouTube URL is the only input. The previous top-five list is filed in `archive/` so a new show does not overwrite it.
2. **Transcript.** English captions are downloaded and rewritten as `transcript.txt`, with a timestamp on every line. That file stays on the machine that runs the job.
3. **Split.** An archivist agent divides the transcript into four or five batches of roughly 25–35 minutes, cut at topic changes. The result is `batches.json`.
4. **Extract.** An editor agent reads each batch and proposes seven candidate clips: five short ones (about 30–90 seconds) and two longer ones (about 90–180 seconds). Each candidate has a time range, an opening line, a closing line, and a one-line on-screen caption.
5. **Rank.** A ranker reads every candidate and keeps five. It prefers a moment that stands alone, opens on a clear point, and ends on a complete thought. It also drafts a short description and a discussion question. The result is `top_5_manifest.txt`.
6. **Human review.** This is the required stop. The review desk lets a person read each candidate in context, swap one out, and confirm the five before any video is cut. Nothing publishes itself.
7. **Cut.** Approved ranges are sliced into local video files. An optional later step can hand those files to a captioning service. Finished video stays on this machine.

Checks reject a batch that is missing clips, a top-five list that is not five items, and timestamps that are not in the transcript. A failed check is sent back to the agent to repair. It is not accepted.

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

API keys are read from the shell. They are never written into this repository.

`CURSOR_API_KEY` runs the ranking agents. Create one at [cursor.com/dashboard/integrations](https://cursor.com/dashboard/integrations).

`OPUSCLIP_API_KEY` is used only for the optional caption-finish step.

The full transcript, the caption files, and the cut MP4s also stay local. GitHub has the code, the tests, the batch plan, the candidate list, and the approved top-five cards.

## Run it

Python 3.11 or newer, plus [ffmpeg](https://ffmpeg.org/) and [yt-dlp](https://github.com/yt-dlp/yt-dlp) on your `PATH`.

```bash
python3 -m venv venv
source venv/bin/activate
pip install -e ".[dev]"
pip install yt-dlp
export CURSOR_API_KEY="your-key"
export OPUSCLIP_API_KEY="your-key"   # only for the optional finish step
```

Open the review desk:

```bash
desk
```

Then go to [http://127.0.0.1:8765/](http://127.0.0.1:8765/).

Or run the pipeline from the command line. A full run stops after the top five are chosen and the clips are cut:

```bash
orchestrate "https://www.youtube.com/watch?v=VIDEO_ID"
```

Useful partial runs:

```bash
orchestrate "URL" --through ranker    # stop before B-roll and the cut
orchestrate "URL" --from ranker       # re-rank the candidates already on disk
orchestrate "URL" --dry-run           # print the steps and exit
pytest
```

Start `desk` from the same activated environment the keys were exported in. The desk reads those variables when it launches.
