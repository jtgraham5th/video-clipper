"""Shot lists for the long clips. Parsing and checks only."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

import slice_manifest

from pipeline.checks import CheckError

ASSET_TYPES = (
    "Headline Screenshot",
    "Field Video",
    "Real Person Photo",
    "AI Metaphor Image",
)
_CUE_RE = re.compile(r"^###\s*Cue\s+(?P<number>\d+)\s*$", re.IGNORECASE)
_RANGE_RE = re.compile(
    r"^-\s*(?P<kind>Clip|Source)\s+range:\s*\[(?P<start>\d{2}:\d{2}:\d{2})\]\s*to\s*\[(?P<end>\d{2}:\d{2}:\d{2})\]",
    re.IGNORECASE,
)
_FIELD_RE = re.compile(
    r"^-\s*(?P<name>Spoken anchor|Asset type|Search query):\s*(?P<value>.+)$",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class Cue:
    number: int
    clip_start: int
    clip_end: int
    source_start: int
    source_end: int
    spoken_anchor: str
    asset_type: str
    search_query: str


def deep_dive_clips(path: Path) -> list[slice_manifest.Clip]:
    try:
        clips = slice_manifest.parse_manifest(path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise CheckError(f"{path.name} was not written.") from exc
    except slice_manifest.ManifestError as exc:
        raise CheckError(f"{path.name} could not be parsed: {exc}") from exc
    found = [clip for clip in clips if (clip.tier or "").lower() == "deep-dive"]
    if not found:
        raise CheckError(f"{path.name} has no Tier 2 deep-dive clips.")
    return found


def check_shot_list(path: Path, clip: slice_manifest.Clip, transcript: str) -> None:
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError as exc:
        raise CheckError(f"{path.name} was not written.") from exc
    if f"## Clip {clip.clip_id}" not in text:
        raise CheckError(f"{path.name} must start with a heading for clip {clip.clip_id}.")
    cues = _parse_cues(text, path.name)
    if not 3 <= len(cues) <= 5:
        raise CheckError(f"{path.name} needs 3 to 5 cues, found {len(cues)}.")
    spoken = _normalize(transcript)
    origin = int(clip.start_seconds)
    duration = int(round(clip.duration))
    previous_end = -1
    for cue in cues:
        if cue.clip_end - cue.clip_start < 2 or cue.clip_end - cue.clip_start > 6:
            raise CheckError(
                f"{path.name} cue {cue.number} must cover 2 to 6 seconds of the cut."
            )
        if cue.clip_start < 0 or cue.clip_end > duration + 1:
            raise CheckError(f"{path.name} cue {cue.number} falls outside the cut.")
        if cue.clip_start < previous_end:
            raise CheckError(f"{path.name} cue {cue.number} overlaps the previous cue.")
        previous_end = cue.clip_end
        if abs(cue.source_start - (origin + cue.clip_start)) > 1:
            raise CheckError(
                f"{path.name} cue {cue.number} source time does not match the cut time."
            )
        if abs((cue.source_end - cue.source_start) - (cue.clip_end - cue.clip_start)) > 1:
            raise CheckError(f"{path.name} cue {cue.number} source duration does not match the cut.")
        if cue.asset_type not in ASSET_TYPES:
            raise CheckError(
                f"{path.name} cue {cue.number} asset type must be one of: {', '.join(ASSET_TYPES)}."
            )
        if _normalize(cue.spoken_anchor) not in spoken:
            raise CheckError(
                f"{path.name} cue {cue.number} spoken anchor is not in the clip transcript."
            )


def _parse_cues(text: str, name: str) -> list[Cue]:
    blocks: list[tuple[int, list[str]]] = []
    current: tuple[int, list[str]] | None = None
    for raw in text.splitlines():
        line = raw.strip()
        match = _CUE_RE.match(line)
        if match:
            if current is not None:
                blocks.append(current)
            current = (int(match.group("number")), [])
            continue
        if current is not None and line:
            current[1].append(line)
    if current is not None:
        blocks.append(current)
    if not blocks:
        raise CheckError(f"{name} has no ### Cue sections.")

    cues: list[Cue] = []
    for index, (number, lines) in enumerate(blocks, 1):
        if number != index:
            raise CheckError(f"{name} cue numbers must be 1..N in order.")
        fields: dict[str, str] = {}
        for line in lines:
            range_match = _RANGE_RE.match(line)
            if range_match:
                kind = range_match.group("kind").lower()
                fields[f"{kind}_start"] = range_match.group("start")
                fields[f"{kind}_end"] = range_match.group("end")
                continue
            field_match = _FIELD_RE.match(line)
            if field_match:
                fields[field_match.group("name").lower()] = field_match.group("value").strip().strip('"')
        missing = [
            label
            for label in ("clip_start", "source_start", "spoken anchor", "asset type", "search query")
            if label not in fields or not fields[label]
        ]
        if missing:
            raise CheckError(f"{name} cue {number} is missing {', '.join(missing)}.")
        cues.append(
            Cue(
                number=number,
                clip_start=_seconds(fields["clip_start"]),
                clip_end=_seconds(fields["clip_end"]),
                source_start=_seconds(fields["source_start"]),
                source_end=_seconds(fields["source_end"]),
                spoken_anchor=fields["spoken anchor"],
                asset_type=fields["asset type"],
                search_query=fields["search query"],
            )
        )
    return cues


def _seconds(value: str) -> int:
    hours, minutes, seconds = (int(part) for part in value.split(":"))
    return hours * 3600 + minutes * 60 + seconds


def _normalize(text: str) -> str:
    text = text.replace("’", "'").replace("“", '"').replace("”", '"')
    return re.sub(r"\s+", " ", text).strip().lower()
