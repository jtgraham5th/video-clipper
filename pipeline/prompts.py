"""The Cursor prompts from the manual clipping workflow."""

from __future__ import annotations


def archivist_prompt() -> str:
    return """You are an expert broadcast archivist. Read ./transcript.txt in this directory and divide it into 4 to 5 balanced, logical batches (roughly 25 to 35 minutes each).

Every transcript line starts with a real caption time, like [00:22:18]. Use those times. Do not invent a timestamp that is not in the file.

Rules:
1. Place batch cuts at natural break points: sponsor reads, guest intros/farewells, or major topic shifts.
2. Provide exact start and end timestamps in HH:MM:SS for each batch.
3. The batches must cover the whole transcript without gaps or overlaps. The next batch starts at the previous batch's end.
4. Include a 1-sentence summary of the main subjects inside each block.

Write only ./batches.json, using this schema:
[{"batch": 1, "start": "HH:MM:SS", "end": "HH:MM:SS", "focus": "..."}]
"""


def editor_prompt(batch: dict[str, object], excerpt: str) -> str:
    number = batch["batch"]
    return f"""You are an elite short-form video editor specializing in YouTube Shorts, TikTok, and Reels.

Analyzing BATCH {number} of the transcript: {batch["start"]} to {batch["end"]}.
Focus: {batch["focus"]}

The transcript lines for this batch are below. Each line starts with its caption time. Extract 7 candidate clips:
- 5 Micro-Clips (30 to 90 seconds)
- 2 Deep-Dive Clips (90 to 180 seconds)

Rules:
- Hook (0-3s): Start on an active assertion or provocative question. Never start on filler or pronouns without context.
- Outro: Conclude cleanly on a definitive punchline or resolution.
- Buffer: Add a 2-second pre-roll and 2-second post-roll buffer to every timestamp range.
- Top-of-Screen Context Overlay Rules:
  1. Length: 6 to 10 words strictly.
  2. Selection: Select ONE of the following 4 archetypes that best fits the clip's core energy:
     - Archetype A (Confrontation / Conflict): "[Subject] calls out / confronts [Target] over [Issue]"
     - Archetype B (Direct Quote / Stakes): "‘[Key Quote Fragment]’ — [Speaker] on [Core Issue]"
     - Archetype C (The Reality Check): "Why [Person/Group] is facing backlash / panicking over [Event]"
     - Archetype D (Counter-Narrative): "What everyone missed about [Subject / Historic Moment]"
  3. Context-First: A viewer watching on mute must instantly understand who is speaking and what is at stake without vague clickbait.

Write only ./candidates/batch-{number}.txt. Use this format, including the batch header:

## Batch {number}

### Clip {number}.1 — TIER 1 (Micro): Working Title
- Slicing Range: [HH:MM:SS] to [HH:MM:SS] (~XXs)
- Hook Line (0-3s): "Exact first sentence"
- Payoff Line: "Exact final sentence"
- Top-of-Screen Context Overlay: "[One of the 4 archetypes]"
Number the clips {number}.1 through {number}.7. The first five are TIER 1 (Micro). The last two are TIER 2 (Deep-Dive).

Transcript:
{excerpt}
"""


def ranker_prompt(*, keep_current: bool = False) -> str:
    locked = ""
    if keep_current:
        locked = """The five clips already in ./top_5_manifest.txt are the current selection. Redo that file in place for those clips only.
Do not add, drop, or replace a clip. Do not change any TIER label, even if the mix is not 3 Micro / 2 Deep-Dive.
Copy each batch header, heading, slicing range, hook line, payoff line, and Top-of-Screen Context Overlay unchanged.
Replace only the Description and Comment Question lines, using the rules below.

"""
    return locked + """Read ./candidates_manifest.txt in this directory. It contains raw candidate clips extracted from a long-form broadcast.

Evaluate all candidates and select strictly the TOP 5 most viral clips:
- 3 Tier 1 Micro-Clips (30-60s)
- 2 Tier 2 Deep-Dive Clips (90-180s)

Evaluation & Prioritization Rubric:
1. Cultural & Topical Heat (Highest Weight): Prioritize clips discussing active national flashpoints, economic pain points (inflation, rent, gas), high-profile political figures, or intense moral/cultural debates over niche procedural topics.
2. Emotional Cadence & Tension: Prioritize sharp rhetoric, moral clarity, righteous frustration, or cross-partisan confrontation over mild conversational banter.
3. Standalone Hook: The opening sentence must immediately communicate what is at stake without requiring earlier context.
4. Completeness: Resolves cleanly on a memorable point or punchline.

Write only ./top_5_manifest.txt. Keep each selected clip in its original format, including the ## Batch header, the slicing range, the hook, the payoff, and the Top-of-Screen Context Overlay, so slice_manifest.py can parse it. Then add two lines:

- Description: A high-converting YouTube Shorts description adhering to this exact 4-part structure on one single line:
  1. 3 to 5 searchable hashtags with no spaces (e.g., #JoyReid #ByronDonalds #FloridaPolitics #BlackVoters).
  2. A sharp, 1 to 2 sentence high-stakes editorial summary of the central clash or revelation (avoid passive language like "she talks about" or "she traces that idea").
  3. Source credit with the program/creator handle: "Via @[ShowOrHostHandle]".
  4. Channel sign-off tagline: "Subscribe to Black Reel News for daily unfiltered political analysis & cultural perspectives. Like & share to join the conversation."

- Comment Question: A provocative, community-focused editorial debate prompt designed to drive immediate comments. Use town-hall or debate-stage framing:
  * Frame choices or consequences directly (e.g., "Is [Action A] a strategic betrayal or simple political reality?" or "Where does accountability lie when [Condition] happens?").
  * Never ask generic questions like "What do you think?" or passive questions like "What is the strategist missing?".
  * Make the viewer pick a stance, identify a solution, or challenge the premise raised in the clip.
  
## Batch N
### Clip N.N — TIER 1 (Micro): Title
- Slicing Range: [HH:MM:SS] to [HH:MM:SS] (~XXs)
- Hook Line (0-3s): "..."
- Payoff Line: "..."
- Top-of-Screen Context Overlay: "..."
- Description: "#Tag1 #Tag2 #Tag3 A fiery exchange breaks out over [issue] as [Speaker] calls out [Target] for [action]. Via @[SourceHandle]. Subscribe to Black Reel News for daily unfiltered political analysis & cultural perspectives. Like & share to join the conversation."
- Comment Question: "[Sharp, decisive debate prompt targeting the moral or political conflict]?"

Output the five clips and nothing else.
"""


def shot_list_prompt(clip_id: str, title: str, start: str, end: str, excerpt: str) -> str:
    return f"""You are a news picture editor. This cut is clip {clip_id}, "{title}".
The broadcast slice is {start} to {end}. The cut file starts at 00:00:00 when the broadcast is at {start}.
A clip time of 00:00:14 is broadcast time {start} plus 14 seconds.

Read the transcript below and choose 3 to 5 cutaways. Each cutaway covers 2 to 4 seconds.
Prefer a headline, a field video, or a real photo. Use an AI metaphor image only when the line is a metaphor and a real photo would be misleading.

Write only ./broll/{clip_id}.txt in this exact shape:

## Clip {clip_id} — {title}

### Cue 1
- Clip range: [00:00:14] to [00:00:18]
- Source range: [HH:MM:SS] to [HH:MM:SS]
- Spoken anchor: "exact words from the transcript"
- Asset type: Headline Screenshot
- Search query: the exact search or image prompt

Asset type must be one of: Headline Screenshot, Field Video, Real Person Photo, AI Metaphor Image.
The spoken anchor must be copied from the transcript. Number the cues from 1.

Transcript:
{excerpt}
"""


def repair_prompt(problem: str) -> str:
    return (
        "The file you just wrote failed a check. Fix that same file in place.\n\n"
        f"{problem.strip()}\n"
    )
