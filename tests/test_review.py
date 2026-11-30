from pathlib import Path

import pytest

from pipeline.review import (
    missing_publish_copy,
    parse_blocks,
    select_top,
    swap_blocks,
    tier_warning,
    write_top_five,
)


CANDIDATES = """## Batch 1

### Clip 1.1 — TIER 1 (Micro): First Candidate
- Slicing Range: [00:01:00] to [00:01:40] (~40s)
- Hook Line (0-3s): "One."
- Payoff Line: "Done one."
- Top-of-Screen Context Overlay: "First overlay"

### Clip 1.2 — TIER 1 (Micro): Second Candidate
- Slicing Range: [00:02:00] to [00:02:45] (~45s)
- Hook Line (0-3s): "Two."
- Payoff Line: "Done two."
- Top-of-Screen Context Overlay: "Second overlay"

## Batch 2

### Clip 2.1 — TIER 2 (Deep-Dive): Deep Candidate
- Slicing Range: [00:10:00] to [00:12:00] (~120s)
- Hook Line (0-3s): "Deep."
- Payoff Line: "Done deep."
- Top-of-Screen Context Overlay: "Deep overlay"
"""

TOP = """## Batch 1

### Clip 1.1 — TIER 1 (Micro): First Candidate
- Slicing Range: [00:01:00] to [00:01:40] (~40s)
- Hook Line (0-3s): "One."
- Payoff Line: "Done one."
- Top-of-Screen Context Overlay: "First overlay"
- Description: "#One summary Via @Show. Subscribe to Black Reel News for daily unfiltered political analysis & cultural perspectives. Like & share to join the conversation."
- Comment Question: "Is this the right call?"

## Batch 3

### Clip 3.1 — TIER 1 (Micro): Keep Me
- Slicing Range: [00:03:00] to [00:03:40] (~40s)
- Hook Line (0-3s): "Keep."
- Payoff Line: "Kept."
- Top-of-Screen Context Overlay: "Keep overlay"
- Description: "#Keep summary Via @Show. Subscribe to Black Reel News for daily unfiltered political analysis & cultural perspectives. Like & share to join the conversation."
- Comment Question: "Should this stay?"

## Batch 4

### Clip 4.1 — TIER 1 (Micro): Also Keep
- Slicing Range: [00:04:00] to [00:04:50] (~50s)
- Hook Line (0-3s): "Also."
- Payoff Line: "Also kept."
- Top-of-Screen Context Overlay: "Also overlay"
- Description: "#Also summary Via @Show. Subscribe to Black Reel News for daily unfiltered political analysis & cultural perspectives. Like & share to join the conversation."
- Comment Question: "Keep this too?"

## Batch 2

### Clip 2.7 — TIER 2 (Deep-Dive): Deep Keep
- Slicing Range: [00:20:00] to [00:22:00] (~120s)
- Hook Line (0-3s): "Deep keep."
- Payoff Line: "Deep kept."
- Top-of-Screen Context Overlay: "Deep keep overlay"
- Description: "#Deep summary Via @Show. Subscribe to Black Reel News for daily unfiltered political analysis & cultural perspectives. Like & share to join the conversation."
- Comment Question: "Deep keep?"

## Batch 5

### Clip 5.1 — TIER 2 (Deep-Dive): Another Deep
- Slicing Range: [00:30:00] to [00:32:30] (~150s)
- Hook Line (0-3s): "Another."
- Payoff Line: "Another kept."
- Top-of-Screen Context Overlay: "Another overlay"
- Description: "#Another summary Via @Show. Subscribe to Black Reel News for daily unfiltered political analysis & cultural perspectives. Like & share to join the conversation."
- Comment Question: "Another deep?"
"""


def test_swap_replaces_one_clip_and_keeps_the_other_four():
    top = parse_blocks(TOP)
    candidates = parse_blocks(CANDIDATES)
    updated = swap_blocks(top, candidates, top_id="1.1", candidate_id="1.2")
    assert [block.clip_id for block in updated] == ["1.2", "3.1", "4.1", "2.7", "5.1"]
    assert updated[0].title == "Second Candidate"
    assert "Description" not in updated[0].fields
    assert "#Keep" in updated[1].fields["Description"]


def test_write_top_five_preserves_swapped_block(tmp_path: Path):
    top = parse_blocks(TOP)
    candidates = parse_blocks(CANDIDATES)
    updated = swap_blocks(top, candidates, top_id="1.1", candidate_id="1.2")
    path = tmp_path / "top_5_manifest.txt"
    write_top_five(path, updated)
    rewritten = parse_blocks(path.read_text(encoding="utf-8"))
    assert [block.clip_id for block in rewritten] == ["1.2", "3.1", "4.1", "2.7", "5.1"]
    assert rewritten[0].batch == "1"
    assert rewritten[1].title == "Keep Me"


def test_tier_warning_when_deep_dive_count_drops():
    top = parse_blocks(TOP)
    candidates = parse_blocks(CANDIDATES)
    updated = swap_blocks(top, candidates, top_id="2.7", candidate_id="1.2")
    warning = tier_warning(updated)
    assert warning is not None
    assert "Deep-Dive" in warning


def test_cannot_swap_a_clip_already_in_the_top_five():
    top = parse_blocks(TOP)
    candidates = parse_blocks(CANDIDATES)
    with pytest.raises(ValueError, match="already"):
        swap_blocks(top, candidates, top_id="3.1", candidate_id="1.1")


def test_select_top_keeps_order_from_the_pool():
    pool = parse_blocks(CANDIDATES) + parse_blocks(TOP)
    selected = select_top(pool, ["1.2", "3.1", "2.7"])
    assert [block.clip_id for block in selected] == ["1.2", "3.1", "2.7"]


def test_missing_publish_copy_finds_swapped_in_candidates():
    top = parse_blocks(TOP)
    candidates = parse_blocks(CANDIDATES)
    updated = swap_blocks(top, candidates, top_id="1.1", candidate_id="1.2")
    assert missing_publish_copy(updated) == ["1.2"]
