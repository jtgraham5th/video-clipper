"""Create and edit custom candidate clips from a chosen time range."""

from __future__ import annotations

import re
from pathlib import Path

from pipeline.review import ClipBlock
from pipeline.transcript import CaptionError, excerpt, read_transcript
from slice_manifest import canonical_timestamp, timestamp_to_seconds

CUSTOM_BATCH = "Custom"
MAX_DURATION_SECONDS = 180
_CUSTOM_ID = re.compile(r"^C\.(?P<n>\d+)$", re.I)
_WORD = re.compile(r"[A-Za-z0-9']+")
_FILLER = re.compile(
    r"^(um+|uh+|ah+|oh+|like|you know|so|and|but|well|okay|ok|yeah|right)\b",
    re.I,
)


def source_duration_seconds(root: Path, blocks: list[ClipBlock] | None = None) -> float:
    """Best available source length: transcript end, else farthest clip end."""
    path = root / "transcript.txt"
    if path.is_file():
        try:
            rows = read_transcript(path)
        except CaptionError:
            rows = []
        if rows:
            return float(rows[-1][0] + 15)
    farthest = 0.0
    for block in blocks or []:
        if block.end:
            try:
                farthest = max(farthest, timestamp_to_seconds(block.end))
            except ValueError:
                continue
    return farthest


def next_custom_clip_id(blocks: list[ClipBlock]) -> str:
    highest = 0
    for block in blocks:
        match = _CUSTOM_ID.match(block.clip_id.strip())
        if match:
            highest = max(highest, int(match.group("n")))
    return f"C.{highest + 1}"


def validate_range(start: str, end: str, *, source_duration: float | None = None) -> tuple[str, str, float]:
    start_ts = canonical_timestamp(start.strip())
    end_ts = canonical_timestamp(end.strip())
    start_s = timestamp_to_seconds(start_ts)
    end_s = timestamp_to_seconds(end_ts)
    if end_s <= start_s:
        raise ValueError("End time must be after start time.")
    duration = end_s - start_s
    if duration > MAX_DURATION_SECONDS + 0.05:
        raise ValueError(f"Custom clips can be at most {MAX_DURATION_SECONDS // 60} minutes.")
    if start_s < 0:
        raise ValueError("Start time cannot be negative.")
    if source_duration is not None and source_duration > 0 and start_s >= source_duration:
        raise ValueError("Start time is past the end of the source.")
    if source_duration is not None and source_duration > 0 and end_s > source_duration + 1:
        raise ValueError("End time is past the end of the source.")
    return start_ts, end_ts, duration


def build_custom_block(
    root: Path,
    *,
    start: str,
    end: str,
    clip_id: str,
    source_duration: float | None = None,
    existing: ClipBlock | None = None,
) -> ClipBlock:
    start_ts, end_ts, duration = validate_range(start, end, source_duration=source_duration)
    copy = generate_copy(root, start_ts, end_ts)
    tier_name, tier_num = _tier_for_duration(duration)
    batch = CUSTOM_BATCH
    title = copy["title"]
    if existing is not None:
        batch = existing.batch or CUSTOM_BATCH
        if batch != CUSTOM_BATCH and existing.title.strip():
            title = existing.title.strip()
        elif batch == CUSTOM_BATCH:
            title = copy["title"]
    fields = {
        "Slicing Range": f"[{start_ts}] to [{end_ts}] (~{int(round(duration))}s)",
        "Hook Line (0-3s)": copy["hook"],
        "Payoff Line": copy["payoff"],
        "Top-of-Screen Context Overlay": copy["overlay"],
    }
    if existing is not None:
        for key in ("Description", "Comment Question"):
            value = existing.fields.get(key, "").strip()
            if value and existing.start == start_ts and existing.end == end_ts:
                fields[key] = value
    text = format_clip_text(clip_id, batch, tier_num, tier_name, title, fields)
    return ClipBlock(
        clip_id=clip_id,
        batch=batch,
        tier=tier_name,
        title=title,
        start=start_ts,
        end=end_ts,
        duration=duration,
        fields=fields,
        text=text,
    )


def generate_copy(root: Path, start: str, end: str) -> dict[str, str]:
    path = root / "transcript.txt"
    if not path.is_file():
        raise RuntimeError("transcript.txt is required to generate hook, payoff, and overlay.")
    rows = read_transcript(path)
    window = excerpt(rows, start, end, last=True)
    lines = [_line_text(line) for line in window.splitlines() if _line_text(line)]
    if not lines:
        raise ValueError("No transcript lines fall inside that range. Pick a spoken section.")
    hook = _quote(_pick_hook(lines))
    payoff = _quote(_pick_payoff(lines))
    overlay = _overlay_from_lines(lines)
    title = _title_from_overlay(overlay)
    return {"hook": hook, "payoff": payoff, "overlay": overlay, "title": title}


def format_clip_text(
    clip_id: str,
    batch: str,
    tier_num: int,
    tier_name: str,
    title: str,
    fields: dict[str, str],
) -> str:
    lines = [
        f"## Batch {batch}",
        "",
        f"### Clip {clip_id} — TIER {tier_num} ({tier_name}): {title}",
    ]
    for label, value in fields.items():
        lines.append(f"- {label}: {value}")
    return "\n".join(lines).strip() + "\n"


def write_candidates(path: Path, blocks: list[ClipBlock]) -> None:
    """Rewrite candidates_manifest.txt, keeping Custom clips in their own batch section."""
    if not blocks:
        path.write_text("", encoding="utf-8")
        return
    order: list[str] = []
    grouped: dict[str, list[ClipBlock]] = {}
    for block in blocks:
        batch = block.batch or "?"
        if batch not in grouped:
            order.append(batch)
            grouped[batch] = []
        grouped[batch].append(block)
    if CUSTOM_BATCH in order:
        order = [CUSTOM_BATCH] + [batch for batch in order if batch != CUSTOM_BATCH]
    parts: list[str] = []
    for batch in order:
        parts.append(f"## Batch {batch}")
        for block in grouped[batch]:
            body = _body_without_batch_header(block.text)
            parts.append(body.strip())
    path.write_text("\n\n".join(parts).strip() + "\n", encoding="utf-8")


def replace_block(blocks: list[ClipBlock], updated: ClipBlock) -> list[ClipBlock]:
    found = False
    next_blocks: list[ClipBlock] = []
    for block in blocks:
        if block.clip_id == updated.clip_id:
            next_blocks.append(updated)
            found = True
        else:
            next_blocks.append(block)
    if not found:
        raise ValueError(f"Clip {updated.clip_id} is not in the candidate list.")
    return next_blocks


def upsert_custom(blocks: list[ClipBlock], block: ClipBlock) -> list[ClipBlock]:
    existing_ids = {item.clip_id for item in blocks}
    if block.clip_id in existing_ids:
        return replace_block(blocks, block)
    return [block, *blocks]


def _body_without_batch_header(text: str) -> str:
    lines = []
    for raw in text.splitlines():
        if re.match(r"^##\s*Batch\s+", raw.strip(), re.I):
            continue
        lines.append(raw.rstrip())
    return "\n".join(lines).strip()


def _tier_for_duration(duration: float) -> tuple[str, int]:
    if duration <= 90:
        return "Micro", 1
    return "Deep-Dive", 2


def _line_text(raw: str) -> str:
    return re.sub(r"^\[\d{2}:\d{2}:\d{2}\]\s*", "", raw).strip()


def _pick_hook(lines: list[str]) -> str:
    for line in lines[:6]:
        cleaned = _clean_spoken(line)
        if cleaned and not _FILLER.match(cleaned) and len(cleaned.split()) >= 3:
            return cleaned
    return _clean_spoken(lines[0]) or lines[0]


def _pick_payoff(lines: list[str]) -> str:
    for line in reversed(lines[-6:]):
        cleaned = _clean_spoken(line)
        if cleaned and len(cleaned.split()) >= 3:
            return cleaned
    return _clean_spoken(lines[-1]) or lines[-1]


def _clean_spoken(text: str) -> str:
    text = re.sub(r"\s+", " ", text).strip(" \"'")
    text = re.sub(r"^(and|but|so|well)\s+", "", text, flags=re.I)
    return text.strip()


def _quote(text: str) -> str:
    cleaned = text.strip().strip('"')
    return f'"{cleaned}"'


def _overlay_from_lines(lines: list[str]) -> str:
    blob = " ".join(lines[:8])
    words = [word for word in _WORD.findall(blob) if len(word) > 2][:12]
    if not words:
        return "Custom clip from the source video"
    # Prefer a confrontation-style overlay when a clear subject/target pair appears.
    subject = words[0].title() if words else "Speaker"
    focus = " ".join(words[1:5]).strip() or "the moment"
    overlay = f"{subject} on {focus}"
    parts = overlay.split()
    if len(parts) > 10:
        overlay = " ".join(parts[:10])
    if len(parts) < 6 and len(words) > 5:
        overlay = " ".join(words[:8]).title()
    return overlay.strip()


def _title_from_overlay(overlay: str) -> str:
    title = re.sub(r"[\"“”]", "", overlay).strip()
    words = title.split()
    if len(words) > 8:
        title = " ".join(words[:8])
    return title or "Custom Clip"
