"""Validate the files the agents are asked to write."""

from __future__ import annotations

import json
import re
from pathlib import Path

import slice_manifest

TIME_RE = re.compile(r"^\d{2}:\d{2}:\d{2}$")


def load_batches(path: Path, rows: list[tuple[int, str]]) -> list[dict[str, object]]:
    try:
        payload = json.loads(_json_text(path.read_text(encoding="utf-8")))
    except FileNotFoundError as exc:
        raise CheckError(f"{path.name} was not written.") from exc
    except json.JSONDecodeError as exc:
        raise CheckError(f"{path.name} is not valid JSON: {exc}") from exc
    if not isinstance(payload, list) or not payload:
        raise CheckError(f"{path.name} must be a non-empty JSON list.")

    batches: list[dict[str, object]] = []
    for index, item in enumerate(payload, 1):
        if not isinstance(item, dict):
            raise CheckError(f"Batch entry {index} is not an object.")
        try:
            number = int(item["batch"])
            start = str(item["start"])
            end = str(item["end"])
            focus = str(item["focus"]).strip()
        except (KeyError, TypeError, ValueError) as exc:
            raise CheckError(
                "Each batch needs integer batch, HH:MM:SS start, HH:MM:SS end, and focus."
            ) from exc
        if number != index:
            raise CheckError(f"Batch numbers must be 1..N in order. Found {number} at position {index}.")
        if TIME_RE.match(start) is None or TIME_RE.match(end) is None:
            raise CheckError(f"Batch {number} times must be HH:MM:SS.")
        if _seconds(end) <= _seconds(start):
            raise CheckError(f"Batch {number} ends at or before it starts.")
        if not focus:
            raise CheckError(f"Batch {number} is missing a focus.")
        batches.append({"batch": number, "start": start, "end": end, "focus": focus})

    span = rows[-1][0] - rows[0][0]
    if span >= 100 * 60 and len(batches) not in {4, 5}:
        raise CheckError(f"A transcript this long needs 4 or 5 batches, found {len(batches)}.")
    if batches[0]["start"] != "00:00:00" and _seconds(str(batches[0]["start"])) > rows[0][0]:
        raise CheckError("The first batch starts after the transcript begins.")
    if _seconds(str(batches[-1]["end"])) < rows[-1][0]:
        raise CheckError("The last batch ends before the transcript ends.")
    for previous, current in zip(batches, batches[1:]):
        if previous["end"] != current["start"]:
            raise CheckError(
                f"Batch {previous['batch']} ends at {previous['end']}, "
                f"but batch {current['batch']} starts at {current['start']}."
            )
    return batches


def check_batch_file(path: Path, number: int) -> None:
    clips = _clips(path)
    if any(clip.batch != str(number) for clip in clips):
        raise CheckError(f"{path.name} must use the header '## Batch {number}'.")
    micro = [clip for clip in clips if (clip.tier or "").lower() == "micro"]
    deep = [clip for clip in clips if (clip.tier or "").lower() == "deep-dive"]
    if len(clips) != 7 or len(micro) != 5 or len(deep) != 2:
        raise CheckError(
            f"{path.name} needs 5 TIER 1 (Micro) clips and 2 TIER 2 (Deep-Dive) clips. "
            f"Found {len(micro)} micro, {len(deep)} deep-dive, {len(clips)} total."
        )
    _check_durations(path.name, micro, low=30, high=90)
    _check_durations(path.name, deep, low=90, high=180)


def check_top_five(path: Path) -> None:
    clips = _clips(path)
    micro = [clip for clip in clips if (clip.tier or "").lower() == "micro"]
    deep = [clip for clip in clips if (clip.tier or "").lower() == "deep-dive"]
    if len(clips) != 5 or len(micro) != 3 or len(deep) != 2:
        raise CheckError(
            f"{path.name} needs 3 TIER 1 (Micro) clips and 2 TIER 2 (Deep-Dive) clips. "
            f"Found {len(micro)} micro, {len(deep)} deep-dive, {len(clips)} total."
        )
    _check_durations(path.name, micro, low=30, high=60)
    _check_durations(path.name, deep, low=90, high=180)
    _check_publish_copy(path)


def check_top_five_publish_copy(path: Path) -> None:
    """Require five clips with posting copy. Tier mix may be manual."""
    clips = _clips(path)
    if len(clips) != 5:
        raise CheckError(f"{path.name} needs exactly 5 clips. Found {len(clips)}.")
    _check_publish_copy(path)


def merge_candidate_files(paths: list[Path], destination: Path) -> None:
    parts = [path.read_text(encoding="utf-8").strip() for path in paths]
    destination.write_text("\n\n".join(parts) + "\n", encoding="utf-8")


class CheckError(Exception):
    """An agent file is missing or does not match the manifest schema."""


def _json_text(text: str) -> str:
    stripped = text.strip()
    if stripped.startswith("```"):
        stripped = re.sub(r"^```(?:json)?\s*", "", stripped)
        stripped = re.sub(r"\s*```$", "", stripped)
    return stripped


def _check_durations(name: str, clips: list[slice_manifest.Clip], *, low: int, high: int) -> None:
    for clip in clips:
        if not low <= clip.duration <= high:
            raise CheckError(
                f"{name} clip {clip.clip_id} is {clip.duration:.0f}s. "
                f"{clip.tier} clips must be {low}-{high}s."
            )


def _check_publish_copy(path: Path) -> None:
    text = path.read_text(encoding="utf-8")
    blocks = re.split(r"(?m)^### Clip\s+", text)[1:]
    if len(blocks) != 5:
        raise CheckError(f"{path.name} needs a description on each of the 5 clips.")
    for block in blocks:
        clip_id = block.split(None, 1)[0]
        description = _copy_field(block, "Description")
        question = _copy_field(block, "Comment Question")
        if description is None:
            raise CheckError(f"{path.name} clip {clip_id} is missing a Description.")
        tag_count = len(re.findall(r"#\w+", description))
        if not 3 <= tag_count <= 5:
            raise CheckError(
                f"{path.name} clip {clip_id} description needs 3 to 5 searchable hashtags at the start."
            )
        if "via @" not in description.lower():
            raise CheckError(f"{path.name} clip {clip_id} description needs a Via @handle credit.")
        if "subscribe to black reel news" not in description.lower():
            raise CheckError(
                f"{path.name} clip {clip_id} description needs the Black Reel News sign-off."
            )
        if question is None:
            raise CheckError(f"{path.name} clip {clip_id} is missing a Comment Question.")
        if not question.endswith("?"):
            raise CheckError(f"{path.name} clip {clip_id} comment question must end with a question mark.")
        lowered = question.lower()
        if "what do you think" in lowered or lowered.startswith("what is "):
            raise CheckError(
                f"{path.name} clip {clip_id} comment question must ask the viewer to take a stance."
            )


def _copy_field(block: str, label: str) -> str | None:
    match = re.search(rf"(?im)^- {re.escape(label)}:\s*(.+)$", block)
    if match is None:
        return None
    return match.group(1).strip().strip('"').strip()


def _clips(path: Path) -> list[slice_manifest.Clip]:
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError as exc:
        raise CheckError(f"{path.name} was not written.") from exc
    try:
        return slice_manifest.parse_manifest(text)
    except slice_manifest.ManifestError as exc:
        raise CheckError(f"{path.name} could not be parsed: {exc}") from exc


def _seconds(value: str) -> int:
    hours, minutes, seconds = (int(part) for part in value.split(":"))
    return hours * 3600 + minutes * 60 + seconds
