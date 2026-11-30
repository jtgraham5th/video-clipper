from pathlib import Path

import pytest

from pipeline.checks import (
    CheckError,
    check_batch_file,
    check_top_five,
    check_top_five_publish_copy,
    load_batches,
    merge_candidate_files,
)
from pipeline.run import _accept_republish, _clip_skeleton

ROOT = Path(__file__).resolve().parents[1]


def _rows(start: str, end: str) -> list[tuple[int, str]]:
    def seconds(value: str) -> int:
        hours, minutes, secs = (int(part) for part in value.split(":"))
        return hours * 3600 + minutes * 60 + secs

    return [(seconds(start), "open"), (seconds(end), "close")]


def test_real_batches_are_contiguous():
    path = ROOT / "batches.json"
    if not path.is_file():
        pytest.skip("batches.json is written by a pipeline run")
    import json

    payload = json.loads(path.read_text(encoding="utf-8"))
    batches = load_batches(path, _rows(payload[0]["start"], payload[-1]["end"]))
    assert batches[0]["end"] == batches[1]["start"]


def test_long_show_rejects_a_single_batch(tmp_path: Path):
    path = tmp_path / "batches.json"
    path.write_text(
        '[{"batch": 1, "start": "00:00:00", "end": "02:00:00", "focus": "everything"}]\n',
        encoding="utf-8",
    )
    with pytest.raises(CheckError, match="4 or 5"):
        load_batches(path, _rows("00:00:00", "02:00:00"))


def test_batch_file_requires_five_micro_and_two_deep(tmp_path: Path):
    path = tmp_path / "batch-1.txt"
    blocks = ["## Batch 1"]
    ranges = [
        ("TIER 1 (Micro)", "00:10:40", 40),
        ("TIER 1 (Micro)", "00:10:50", 50),
        ("TIER 1 (Micro)", "00:10:55", 55),
        ("TIER 1 (Micro)", "00:11:00", 60),
        ("TIER 1 (Micro)", "00:11:10", 70),
        ("TIER 2 (Deep-Dive)", "00:12:00", 120),
        ("TIER 2 (Deep-Dive)", "00:12:30", 150),
    ]
    for index, (tier, end, length) in enumerate(ranges, 1):
        blocks.append(
            f"### Clip 1.{index} — {tier}: Title {index}\n"
            f"- Slicing Range: [00:10:00] to [{end}] (~{length}s)"
        )
    path.write_text("\n".join(blocks) + "\n", encoding="utf-8")
    check_batch_file(path, 1)


def test_top_five_rejects_a_clip_with_no_description(tmp_path: Path):
    path = tmp_path / "top_5_manifest.txt"
    path.write_text(
        """
## Batch 1
### Clip 1.1 — TIER 1 (Micro): One
- Slicing Range: [00:00:00] to [00:00:40] (~40s)
### Clip 1.2 — TIER 1 (Micro): Two
- Slicing Range: [00:01:00] to [00:01:40] (~40s)
### Clip 1.3 — TIER 1 (Micro): Three
- Slicing Range: [00:02:00] to [00:02:40] (~40s)
### Clip 1.4 — TIER 2 (Deep-Dive): Four
- Slicing Range: [00:03:00] to [00:05:00] (~120s)
### Clip 1.5 — TIER 2 (Deep-Dive): Five
- Slicing Range: [00:06:00] to [00:08:00] (~120s)
""",
        encoding="utf-8",
    )
    with pytest.raises(CheckError, match="missing a Description"):
        check_top_five(path)


def test_top_five_rejects_a_description_without_the_posting_format(tmp_path: Path):
    path = tmp_path / "top_5_manifest.txt"
    blocks = []
    ranges = [
        ("TIER 1 (Micro)", "00:00:00", "00:00:40", 40),
        ("TIER 1 (Micro)", "00:01:00", "00:01:40", 40),
        ("TIER 1 (Micro)", "00:02:00", "00:02:40", 40),
        ("TIER 2 (Deep-Dive)", "00:03:00", "00:05:00", 120),
        ("TIER 2 (Deep-Dive)", "00:06:00", "00:08:00", 120),
    ]
    for index, (tier, start, end, length) in enumerate(ranges, 1):
        blocks.append(
            f"### Clip 1.{index} — {tier}: Title {index}\n"
            f"- Slicing Range: [{start}] to [{end}] (~{length}s)\n"
            '- Description: "A long enough summary of the clip without the required posting tags or sign-off."\n'
            '- Comment Question: "Is this a betrayal or a political reality?"'
        )
    path.write_text("\n".join(blocks) + "\n", encoding="utf-8")
    with pytest.raises(CheckError, match="hashtags"):
        check_top_five(path)


def test_top_five_manifest_has_five_unique_clips():
    path = ROOT / "top_5_manifest.txt"
    if not path.is_file():
        pytest.skip("top_5_manifest.txt is written by a pipeline run")
    import slice_manifest

    clips = slice_manifest.parse_manifest(path.read_text(encoding="utf-8"))
    assert len(clips) == 5
    assert len({clip.clip_id for clip in clips}) == 5


def test_publish_copy_accepts_a_manual_tier_mix(tmp_path: Path):
    path = tmp_path / "top_5_manifest.txt"
    ranges = [
        ("TIER 1 (Micro)", "00:00:00", "00:00:40", 40),
        ("TIER 1 (Micro)", "00:01:00", "00:01:40", 40),
        ("TIER 2 (Deep-Dive)", "00:02:00", "00:04:00", 120),
        ("TIER 2 (Deep-Dive)", "00:05:00", "00:07:00", 120),
        ("TIER 2 (Deep-Dive)", "00:08:00", "00:10:00", 120),
    ]
    blocks = []
    for index, (tier, start, end, length) in enumerate(ranges, 1):
        blocks.append(
            f"## Batch 1\n"
            f"### Clip 1.{index} — {tier}: Title {index}\n"
            f"- Slicing Range: [{start}] to [{end}] (~{length}s)\n"
            f"- Hook Line (0-3s): \"Hook {index}.\"\n"
            f"- Payoff Line: \"Payoff {index}.\"\n"
            f"- Top-of-Screen Context Overlay: \"Overlay {index} for the stakes\"\n"
            "- Description: \"#One #Two #Three A sharp clash over the stakes. "
            "Via @JoyAnnReid. Subscribe to Black Reel News for daily unfiltered "
            "political analysis & cultural perspectives. Like & share to join the conversation.\"\n"
            '- Comment Question: "Is this a strategic betrayal or simple political reality?"'
        )
    path.write_text("\n\n".join(blocks) + "\n", encoding="utf-8")
    with pytest.raises(CheckError, match="3 TIER 1"):
        check_top_five(path)
    check_top_five_publish_copy(path)
    _accept_republish(path, _clip_skeleton(path))


def test_merge_keeps_batch_order(tmp_path: Path):
    first = tmp_path / "batch-1.txt"
    second = tmp_path / "batch-2.txt"
    first.write_text("## Batch 1\n", encoding="utf-8")
    second.write_text("## Batch 2\n", encoding="utf-8")
    destination = tmp_path / "candidates_manifest.txt"
    merge_candidate_files([first, second], destination)
    assert destination.read_text(encoding="utf-8") == "## Batch 1\n\n## Batch 2\n"
