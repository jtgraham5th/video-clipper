"""Read candidate and top-five manifests as editable clip blocks."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

from slice_manifest import RANGE_RE, timestamp_to_seconds

_BATCH = re.compile(r"^##\s*Batch\s+(?P<batch>\d+|Custom)\s*$", re.I)
_HEADING = re.compile(
    r"^###\s*Clip\s+(?P<clip_id>C\.\d+|\d+(?:\.\d+)?)(?:\s*[—–:\-]+\s*|\s+)(?P<rest>.+?)\s*$"
)
_TIER = re.compile(r"^TIER\s*(?P<tier>\d+)\s*\((?P<tier_name>[^)]+)\):\s*(?P<title>.+)$", re.I)
_BULLET = re.compile(r"^-\s*(?P<label>[^:]+):\s*(?P<value>.*)\s*$")


@dataclass
class ClipBlock:
    clip_id: str
    batch: str
    tier: str
    title: str
    start: str = ""
    end: str = ""
    duration: float = 0.0
    fields: dict[str, str] = field(default_factory=dict)
    text: str = ""

    def as_dict(self) -> dict[str, object]:
        return {
            "clip_id": self.clip_id,
            "batch": self.batch,
            "tier": self.tier,
            "title": self.title,
            "start": self.start,
            "end": self.end,
            "duration": self.duration,
            "hook": self.fields.get("Hook Line (0-3s)", ""),
            "payoff": self.fields.get("Payoff Line", ""),
            "overlay": self.fields.get("Top-of-Screen Context Overlay", ""),
            "description": self.fields.get("Description", ""),
            "comment_question": self.fields.get("Comment Question", ""),
            "fields": dict(self.fields),
            "text": self.text,
        }


def read_blocks(path: Path) -> list[ClipBlock]:
    if not path.is_file():
        return []
    return parse_blocks(path.read_text(encoding="utf-8"))


def parse_blocks(text: str) -> list[ClipBlock]:
    """Split a manifest into one block per clip, each ready to write back."""
    batch = ""
    blocks: list[ClipBlock] = []
    current: ClipBlock | None = None
    lines: list[str] = []

    def close() -> None:
        nonlocal current, lines
        if current is None:
            return
        body = "\n".join(lines).strip()
        current.text = f"## Batch {current.batch}\n\n{body}".strip() + "\n"
        blocks.append(current)
        current = None
        lines = []

    for raw in text.lstrip("\ufeff").splitlines():
        line = raw.rstrip()
        stripped = line.strip()
        batch_match = _BATCH.match(stripped)
        if batch_match:
            batch = batch_match.group("batch")
            continue
        heading = _HEADING.match(stripped)
        if heading:
            close()
            rest = heading.group("rest").strip()
            tier_match = _TIER.match(rest)
            if tier_match:
                tier = tier_match.group("tier_name").strip()
                title = tier_match.group("title").strip()
            else:
                tier = ""
                title = rest
            current = ClipBlock(
                clip_id=heading.group("clip_id"),
                batch=batch or "?",
                tier=tier,
                title=title.strip(" \"'"),
            )
            lines = [stripped]
            continue
        if current is None:
            continue
        lines.append(stripped)
        bullet = _BULLET.match(stripped)
        if not bullet:
            continue
        label = bullet.group("label").strip()
        value = bullet.group("value").strip()
        current.fields[label] = value
        if label.lower().startswith("slicing range"):
            range_match = RANGE_RE.search(stripped) or re.search(
                r"\[?(?P<start>\d{1,2}:\d{2}(?::\d{2}(?:\.\d+)?)?)\]?\s*(?:to|->|-|–|—)\s*"
                r"\[?(?P<end>\d{1,2}:\d{2}(?::\d{2}(?:\.\d+)?)?)\]?",
                stripped,
                re.I,
            )
            if range_match:
                current.start = range_match.group("start")
                current.end = range_match.group("end")
                try:
                    current.duration = timestamp_to_seconds(current.end) - timestamp_to_seconds(
                        current.start
                    )
                except ValueError:
                    current.duration = 0.0
    close()
    return blocks


def swap_blocks(
    top: list[ClipBlock],
    candidates: list[ClipBlock],
    *,
    top_id: str,
    candidate_id: str,
) -> list[ClipBlock]:
    """Replace one top-five clip with one candidate. The other four stay put."""
    if top_id == candidate_id:
        return list(top)
    top_index = _index(top, top_id, "top 5")
    candidate = _find(candidates, candidate_id, "candidates")
    if any(block.clip_id == candidate_id for block in top):
        raise ValueError(f"Clip {candidate_id} is already in the top 5.")
    replaced = list(top)
    replaced[top_index] = candidate
    return replaced


def write_top_five(path: Path, blocks: list[ClipBlock]) -> None:
    if len(blocks) > 5:
        raise ValueError(f"The top list can hold at most five clips. Got {len(blocks)}.")
    if not blocks:
        path.write_text("", encoding="utf-8")
        return
    path.write_text("\n".join(block.text.strip() + "\n" for block in blocks) + "\n", encoding="utf-8")


def select_top(pool: list[ClipBlock], clip_ids: list[str]) -> list[ClipBlock]:
    """Build an ordered top list from any available clip blocks."""
    if len(clip_ids) != len(set(clip_ids)):
        raise ValueError("The top list cannot contain the same clip twice.")
    if len(clip_ids) > 5:
        raise ValueError("The top list can hold at most five clips.")
    by_id = {block.clip_id: block for block in pool}
    missing = [clip_id for clip_id in clip_ids if clip_id not in by_id]
    if missing:
        raise ValueError("Unknown clip id(s): " + ", ".join(missing))
    return [by_id[clip_id] for clip_id in clip_ids]


def missing_publish_copy(blocks: list[ClipBlock]) -> list[str]:
    """Clip ids that still need a Description or Comment Question."""
    missing: list[str] = []
    for block in blocks:
        description = block.fields.get("Description", "").strip()
        comment = block.fields.get("Comment Question", "").strip()
        if not description or not comment:
            missing.append(block.clip_id)
    return missing


def tier_warning(blocks: list[ClipBlock]) -> str | None:
    """Warn when the five no longer match 3 micro / 2 deep-dive durations."""
    micro = [block for block in blocks if block.tier.lower() == "micro"]
    deep = [block for block in blocks if block.tier.lower() == "deep-dive"]
    problems: list[str] = []
    if len(blocks) != 5 or len(micro) != 3 or len(deep) != 2:
        problems.append(
            f"Need 3 Micro and 2 Deep-Dive clips. Found {len(micro)} micro, {len(deep)} deep-dive."
        )
    for block in micro:
        if block.duration and not 30 <= block.duration <= 60:
            problems.append(f"Clip {block.clip_id} is {block.duration:.0f}s; Micro clips are 30-60s.")
    for block in deep:
        if block.duration and not 90 <= block.duration <= 180:
            problems.append(
                f"Clip {block.clip_id} is {block.duration:.0f}s; Deep-Dive clips are 90-180s."
            )
    return " ".join(problems) if problems else None


def group_by_batch(blocks: list[ClipBlock]) -> list[dict[str, object]]:
    order: list[str] = []
    grouped: dict[str, list[ClipBlock]] = {}
    for block in blocks:
        if block.batch not in grouped:
            order.append(block.batch)
            grouped[block.batch] = []
        grouped[block.batch].append(block)
    if "Custom" in order:
        order = ["Custom"] + [batch for batch in order if batch != "Custom"]
    return [
        {
            "batch": batch,
            "label": "Custom Clip" if batch == "Custom" else f"Batch {batch}",
            "clips": [block.as_dict() for block in grouped[batch]],
        }
        for batch in order
    ]


def _index(blocks: list[ClipBlock], clip_id: str, label: str) -> int:
    for index, block in enumerate(blocks):
        if block.clip_id == clip_id:
            return index
    raise ValueError(f"Clip {clip_id} is not in the {label}.")


def _find(blocks: list[ClipBlock], clip_id: str, label: str) -> ClipBlock:
    return blocks[_index(blocks, clip_id, label)]
