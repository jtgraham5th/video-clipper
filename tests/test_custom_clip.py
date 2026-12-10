from pathlib import Path

from pipeline.custom_clip import (
    CUSTOM_BATCH,
    build_custom_block,
    next_custom_clip_id,
    replace_block,
    source_duration_seconds,
    upsert_custom,
    validate_range,
    write_candidates,
)
from pipeline.review import group_by_batch, parse_blocks, read_blocks
from pipeline.web import Desk


def _write_transcript(root: Path) -> None:
    lines = [
        "[00:01:00] Hold on. You say that but you are elected to apply your judgment.",
        "[00:01:10] The party line was clear and the pressure was intense.",
        "[00:01:20] Your judgment ended up not prevailing over your vote.",
        "[00:02:00] How do you deal with it when the attacks keep coming?",
        "[00:02:30] Belong in these United States of America of ours.",
        "[00:05:00] Closing remarks from the panel.",
    ]
    (root / "transcript.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")


def test_validate_range_enforces_three_minute_cap():
    start, end, duration = validate_range("00:01:00", "00:03:00")
    assert start == "00:01:00"
    assert end == "00:03:00"
    assert duration == 120
    try:
        validate_range("00:01:00", "00:04:01")
        assert False, "expected ValueError"
    except ValueError as exc:
        assert "3 minutes" in str(exc) or "180" in str(exc)


def test_next_custom_clip_id_increments():
    blocks = parse_blocks(
        """## Batch Custom

### Clip C.1 — TIER 1 (Micro): First
- Slicing Range: [00:01:00] to [00:01:40] (~40s)
- Hook Line (0-3s): "One."
- Payoff Line: "Done."
- Top-of-Screen Context Overlay: "Overlay one"

### Clip C.3 — TIER 1 (Micro): Third
- Slicing Range: [00:02:00] to [00:02:40] (~40s)
- Hook Line (0-3s): "Three."
- Payoff Line: "Done three."
- Top-of-Screen Context Overlay: "Overlay three"
"""
    )
    assert next_custom_clip_id(blocks) == "C.4"
    assert next_custom_clip_id([]) == "C.1"


def test_build_custom_block_generates_copy_from_transcript(tmp_path: Path):
    _write_transcript(tmp_path)
    block = build_custom_block(
        tmp_path,
        start="00:01:00",
        end="00:01:25",
        clip_id="C.1",
        source_duration=400,
    )
    assert block.batch == CUSTOM_BATCH
    assert block.clip_id == "C.1"
    assert block.tier == "Micro"
    assert block.start == "00:01:00"
    assert block.end == "00:01:25"
    assert "judgment" in block.fields["Hook Line (0-3s)"].lower()
    assert "vote" in block.fields["Payoff Line"].lower()
    assert block.fields["Top-of-Screen Context Overlay"]
    assert "## Batch Custom" in block.text


def test_write_candidates_puts_custom_section_first(tmp_path: Path):
    _write_transcript(tmp_path)
    custom = build_custom_block(
        tmp_path,
        start="00:01:00",
        end="00:01:25",
        clip_id="C.1",
        source_duration=400,
    )
    other = parse_blocks(
        """## Batch 1

### Clip 1.1 — TIER 1 (Micro): Existing
- Slicing Range: [00:02:00] to [00:02:40] (~40s)
- Hook Line (0-3s): "Existing hook."
- Payoff Line: "Existing payoff."
- Top-of-Screen Context Overlay: "Existing overlay"
"""
    )[0]
    path = tmp_path / "candidates_manifest.txt"
    write_candidates(path, [other, custom])
    text = path.read_text(encoding="utf-8")
    assert text.index("## Batch Custom") < text.index("## Batch 1")
    loaded = read_blocks(path)
    assert [block.clip_id for block in loaded] == ["C.1", "1.1"]
    groups = group_by_batch(loaded)
    assert groups[0]["batch"] == "Custom"
    assert groups[0]["label"] == "Custom Clip"


def test_edit_keeps_batch_and_regenerates_copy(tmp_path: Path):
    _write_transcript(tmp_path)
    existing = parse_blocks(
        """## Batch 1

### Clip 1.2 — TIER 1 (Micro): Judgment vs. the Party Line
- Slicing Range: [00:01:00] to [00:01:40] (~40s)
- Hook Line (0-3s): "Old hook."
- Payoff Line: "Old payoff."
- Top-of-Screen Context Overlay: "Old overlay"
"""
    )[0]
    updated = build_custom_block(
        tmp_path,
        start="00:01:00",
        end="00:01:22",
        clip_id="1.2",
        source_duration=400,
        existing=existing,
    )
    assert updated.batch == "1"
    assert updated.clip_id == "1.2"
    assert updated.title == "Judgment vs. the Party Line"
    assert "Old hook" not in updated.fields["Hook Line (0-3s)"]
    assert updated.end == "00:01:22"


def test_desk_creates_and_edits_custom_clip(tmp_path: Path):
    _write_transcript(tmp_path)
    (tmp_path / "candidates_manifest.txt").write_text(
        """## Batch 1

### Clip 1.1 — TIER 1 (Micro): First
- Slicing Range: [00:02:00] to [00:02:40] (~40s)
- Hook Line (0-3s): "First hook."
- Payoff Line: "First payoff."
- Top-of-Screen Context Overlay: "First overlay"
""",
        encoding="utf-8",
    )
    (tmp_path / "top_5_manifest.txt").write_text("", encoding="utf-8")
    (tmp_path / "source.json").write_text(
        '{"url":"https://www.youtube.com/watch?v=abcdefghijk","video_id":"abcdefghijk",'
        '"channel":"Test","upload_date":"20261117","date":"2026-11-17","abbrev":"tc"}',
        encoding="utf-8",
    )
    desk = Desk(tmp_path)
    desk.step = "review"
    desk.save_custom_clip("00:01:00", "00:01:25")
    snap = desk.snapshot()
    assert snap["candidates"][0]["batch"] == "Custom"
    assert snap["candidates"][0]["label"] == "Custom Clip"
    created = snap["candidates"][0]["clips"][0]
    assert created["clip_id"] == "C.1"
    assert created["start"] == "00:01:00"
    assert "C.1" in (tmp_path / "candidates_manifest.txt").read_text(encoding="utf-8")

    desk.save_custom_clip("00:01:00", "00:01:15", "C.1")
    edited = desk.snapshot()["candidates"][0]["clips"][0]
    assert edited["clip_id"] == "C.1"
    assert edited["end"] == "00:01:15"
    assert edited["duration"] == 15

    replaced = replace_block(desk.candidates, desk.candidates[0])
    assert replaced[0].clip_id == "C.1"
    assert upsert_custom([], desk.candidates[0])[0].clip_id == "C.1"
    assert source_duration_seconds(tmp_path) >= 300
