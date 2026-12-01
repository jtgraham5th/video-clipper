import json
from pathlib import Path

import pytest

from pipeline.web import Desk, _selected_downloads, _tracker_from_line


def test_desk_loads_existing_manifests_from_the_project_root(tmp_path: Path):
    (tmp_path / "candidates_manifest.txt").write_text(
        """## Batch 1

### Clip 1.1 — TIER 1 (Micro): First
- Slicing Range: [00:01:00] to [00:01:40] (~40s)
- Hook Line (0-3s): "One."
- Payoff Line: "Done one."
- Top-of-Screen Context Overlay: "First"

### Clip 1.2 — TIER 1 (Micro): Second
- Slicing Range: [00:02:00] to [00:02:45] (~45s)
- Hook Line (0-3s): "Two."
- Payoff Line: "Done two."
- Top-of-Screen Context Overlay: "Second"
""",
        encoding="utf-8",
    )
    (tmp_path / "top_5_manifest.txt").write_text(
        """## Batch 1

### Clip 1.1 — TIER 1 (Micro): First
- Slicing Range: [00:01:00] to [00:01:40] (~40s)
- Hook Line (0-3s): "One."
- Payoff Line: "Done one."
- Top-of-Screen Context Overlay: "First"
- Description: "#One Via @Show. Subscribe to Black Reel News for daily unfiltered political analysis & cultural perspectives. Like & share to join the conversation."
- Comment Question: "One?"

## Batch 2

### Clip 2.1 — TIER 1 (Micro): Keep A
- Slicing Range: [00:03:00] to [00:03:40] (~40s)
- Hook Line (0-3s): "A."
- Payoff Line: "A done."
- Top-of-Screen Context Overlay: "A"
- Description: "#A Via @Show. Subscribe to Black Reel News for daily unfiltered political analysis & cultural perspectives. Like & share to join the conversation."
- Comment Question: "A?"

## Batch 3

### Clip 3.1 — TIER 1 (Micro): Keep B
- Slicing Range: [00:04:00] to [00:04:50] (~50s)
- Hook Line (0-3s): "B."
- Payoff Line: "B done."
- Top-of-Screen Context Overlay: "B"
- Description: "#B Via @Show. Subscribe to Black Reel News for daily unfiltered political analysis & cultural perspectives. Like & share to join the conversation."
- Comment Question: "B?"

## Batch 4

### Clip 4.1 — TIER 2 (Deep-Dive): Keep C
- Slicing Range: [00:10:00] to [00:12:00] (~120s)
- Hook Line (0-3s): "C."
- Payoff Line: "C done."
- Top-of-Screen Context Overlay: "C"
- Description: "#C Via @Show. Subscribe to Black Reel News for daily unfiltered political analysis & cultural perspectives. Like & share to join the conversation."
- Comment Question: "C?"

## Batch 5

### Clip 5.1 — TIER 2 (Deep-Dive): Keep D
- Slicing Range: [00:20:00] to [00:22:30] (~150s)
- Hook Line (0-3s): "D."
- Payoff Line: "D done."
- Top-of-Screen Context Overlay: "D"
- Description: "#D Via @Show. Subscribe to Black Reel News for daily unfiltered political analysis & cultural perspectives. Like & share to join the conversation."
- Comment Question: "D?"
""",
        encoding="utf-8",
    )
    (tmp_path / "source.json").write_text(
        json.dumps(
            {
                "url": "https://www.youtube.com/watch?v=example",
                "video_id": "example",
                "channel": "Test Channel",
                "upload_date": "20261117",
                "date": "2026-11-17",
                "abbrev": "tc",
            }
        ),
        encoding="utf-8",
    )
    desk = Desk(tmp_path)
    assert desk.step == "review"
    assert desk.tracker == "review"
    assert [block.clip_id for block in desk.top] == ["1.1", "2.1", "3.1", "4.1", "5.1"]
    assert desk.url == "https://www.youtube.com/watch?v=example"
    snap = desk.snapshot()
    available_ids = [clip["clip_id"] for group in snap["candidates"] for clip in group["clips"]]
    assert "1.1" not in available_ids
    assert "1.2" in available_ids
    assert len(snap["top5"]) == 5
    assert snap["workflow"][1]["id"] == "review"
    assert snap["workflow"][1]["status"] == "current"


def test_desk_resumes_done_when_raw_clips_exist(tmp_path: Path):
    test_desk_loads_existing_manifests_from_the_project_root(tmp_path)
    raw = tmp_path / "clips" / "raw"
    raw.mkdir(parents=True)
    for clip_id in ("1.1", "2.1", "3.1", "4.1", "5.1"):
        (raw / f"0_{clip_id}_title.mp4").write_bytes(b"clip")

    desk = Desk(tmp_path)

    assert desk.step == "done"
    assert desk.tracker == "slice"
    assert len(desk.downloads) == 5
    assert all(item["ready"] and item["file"] for item in desk.downloads)
    snap = desk.snapshot()
    assert [step["id"] for step in snap["workflow"]] == ["start", "review", "confirm", "download"]
    assert snap["workflow"][3]["id"] == "download"
    assert snap["workflow"][3]["status"] == "done"


def test_desk_clear_returns_clips_to_the_candidate_list(tmp_path: Path):
    test_desk_loads_existing_manifests_from_the_project_root(tmp_path)
    desk = Desk(tmp_path)
    desk.clear_top()
    snap = desk.snapshot()
    assert snap["top5"] == []
    available_ids = [clip["clip_id"] for group in snap["candidates"] for clip in group["clips"]]
    assert "1.1" in available_ids
    assert "1.2" in available_ids


def test_desk_swap_keeps_four_clips(tmp_path: Path):
    (tmp_path / "candidates_manifest.txt").write_text(
        """## Batch 1

### Clip 1.1 — TIER 1 (Micro): First
- Slicing Range: [00:01:00] to [00:01:40] (~40s)
- Hook Line (0-3s): "One."
- Payoff Line: "Done one."
- Top-of-Screen Context Overlay: "First"

### Clip 1.2 — TIER 1 (Micro): Second
- Slicing Range: [00:02:00] to [00:02:45] (~45s)
- Hook Line (0-3s): "Two."
- Payoff Line: "Done two."
- Top-of-Screen Context Overlay: "Second"
""",
        encoding="utf-8",
    )
    (tmp_path / "top_5_manifest.txt").write_text(
        """## Batch 1

### Clip 1.1 — TIER 1 (Micro): First
- Slicing Range: [00:01:00] to [00:01:40] (~40s)
- Hook Line (0-3s): "One."
- Payoff Line: "Done one."
- Top-of-Screen Context Overlay: "First"
- Description: "#One Via @Show. Subscribe to Black Reel News for daily unfiltered political analysis & cultural perspectives. Like & share to join the conversation."
- Comment Question: "One?"

## Batch 2

### Clip 2.1 — TIER 1 (Micro): Keep A
- Slicing Range: [00:03:00] to [00:03:40] (~40s)
- Hook Line (0-3s): "A."
- Payoff Line: "A done."
- Top-of-Screen Context Overlay: "A"
- Description: "#A Via @Show. Subscribe to Black Reel News for daily unfiltered political analysis & cultural perspectives. Like & share to join the conversation."
- Comment Question: "A?"

## Batch 3

### Clip 3.1 — TIER 1 (Micro): Keep B
- Slicing Range: [00:04:00] to [00:04:50] (~50s)
- Hook Line (0-3s): "B."
- Payoff Line: "B done."
- Top-of-Screen Context Overlay: "B"
- Description: "#B Via @Show. Subscribe to Black Reel News for daily unfiltered political analysis & cultural perspectives. Like & share to join the conversation."
- Comment Question: "B?"

## Batch 4

### Clip 4.1 — TIER 2 (Deep-Dive): Keep C
- Slicing Range: [00:10:00] to [00:12:00] (~120s)
- Hook Line (0-3s): "C."
- Payoff Line: "C done."
- Top-of-Screen Context Overlay: "C"
- Description: "#C Via @Show. Subscribe to Black Reel News for daily unfiltered political analysis & cultural perspectives. Like & share to join the conversation."
- Comment Question: "C?"

## Batch 5

### Clip 5.1 — TIER 2 (Deep-Dive): Keep D
- Slicing Range: [00:20:00] to [00:22:30] (~150s)
- Hook Line (0-3s): "D."
- Payoff Line: "D done."
- Top-of-Screen Context Overlay: "D"
- Description: "#D Via @Show. Subscribe to Black Reel News for daily unfiltered political analysis & cultural perspectives. Like & share to join the conversation."
- Comment Question: "D?"
""",
        encoding="utf-8",
    )
    desk = Desk(tmp_path)
    desk.step = "review"
    from pipeline.review import read_blocks

    desk.candidates = read_blocks(tmp_path / "candidates_manifest.txt")
    desk.top = read_blocks(tmp_path / "top_5_manifest.txt")
    desk.swap("1.1", "1.2")
    assert [block.clip_id for block in desk.top] == ["1.2", "2.1", "3.1", "4.1", "5.1"]


def test_tracker_reads_agent_log_lines():
    assert _tracker_from_line("Already archived at archive/2026-11-12_jrs.txt.") == "archive"
    assert _tracker_from_line("wrote /tmp/transcript.txt") == "captions"
    assert _tracker_from_line("archivist agent_id=abc run_id=1") == "archivist"
    assert _tracker_from_line("editor-2 agent_id=abc run_id=1") == "editors"
    assert _tracker_from_line("ranker status=finished preview=ok") == "ranker"


def test_selected_downloads_keeps_order_and_ready_files_only():
    downloads = [
        {"clip_id": "1.1", "ready": True, "file": "clips/raw/a.mp4"},
        {"clip_id": "2.1", "ready": False, "file": ""},
        {"clip_id": "3.1", "ready": True, "file": "clips/raw/c.mp4"},
    ]
    selected = _selected_downloads(downloads, ["3.1", "1.1"])
    assert [item["clip_id"] for item in selected] == ["3.1", "1.1"]
    with pytest.raises(ValueError, match="2.1"):
        _selected_downloads(downloads, ["2.1"])


def test_replace_clips_deletes_unchecked_files_and_returns_to_review(tmp_path: Path):
    test_desk_loads_existing_manifests_from_the_project_root(tmp_path)
    desk = Desk(tmp_path)
    raw = tmp_path / "clips" / "raw"
    raw.mkdir(parents=True)
    keep = raw / "01_1.1_first.mp4"
    drop = raw / "02_2.1_keepa.mp4"
    keep.write_bytes(b"keep")
    drop.write_bytes(b"drop")
    (tmp_path / "broll").mkdir(exist_ok=True)
    (tmp_path / "broll" / "2.1.txt").write_text("shot list", encoding="utf-8")
    desk.step = "ready_for_opus"
    desk.downloads = [
        {
            "clip_id": "1.1",
            "title": "First",
            "percent": 100.0,
            "file": "clips/raw/01_1.1_first.mp4",
            "ready": True,
        },
        {
            "clip_id": "2.1",
            "title": "Keep A",
            "percent": 100.0,
            "file": "clips/raw/02_2.1_keepa.mp4",
            "ready": True,
        },
        {
            "clip_id": "3.1",
            "title": "Keep B",
            "percent": 100.0,
            "file": "clips/raw/03_3.1.mp4",
            "ready": True,
        },
        {
            "clip_id": "4.1",
            "title": "Keep C",
            "percent": 100.0,
            "file": "clips/raw/04_4.1.mp4",
            "ready": True,
        },
        {
            "clip_id": "5.1",
            "title": "Keep D",
            "percent": 100.0,
            "file": "clips/raw/05_5.1.mp4",
            "ready": True,
        },
    ]
    for item in desk.downloads[2:]:
        (tmp_path / item["file"]).write_bytes(b"x")

    desk.replace_clips(["1.1", "3.1", "4.1"])

    assert desk.step == "review"
    assert [block.clip_id for block in desk.top] == ["1.1", "3.1", "4.1"]
    assert keep.is_file()
    assert not drop.exists()
    assert not (tmp_path / "broll" / "2.1.txt").exists()
    assert [item["clip_id"] for item in desk.downloads] == ["1.1", "3.1", "4.1"]
    workflow = desk.snapshot()["workflow"]
    assert workflow[0]["label"].startswith("1. ")
    assert workflow[1]["status"] == "current"
    assert workflow[3]["clickable"] is False


def test_goto_completed_review_from_download(tmp_path: Path):
    test_desk_loads_existing_manifests_from_the_project_root(tmp_path)
    desk = Desk(tmp_path)
    desk.step = "done"
    desk.downloads = [
        {"clip_id": "1.1", "title": "First", "percent": 100.0, "file": "clips/raw/a.mp4", "ready": True}
    ]
    desk.goto("review")
    assert desk.step == "review"
    assert desk.snapshot()["workflow"][3]["clickable"] is False


def test_workflow_has_no_opus_step(tmp_path: Path):
    test_desk_loads_existing_manifests_from_the_project_root(tmp_path)
    desk = Desk(tmp_path)
    ids = [step["id"] for step in desk.snapshot()["workflow"]]
    assert ids == ["start", "review", "confirm", "download"]
    assert "opus" not in ids


def test_downloads_snapshot_includes_publish_copy(tmp_path: Path):
    test_desk_loads_existing_manifests_from_the_project_root(tmp_path)
    desk = Desk(tmp_path)
    downloads = desk.snapshot()["downloads"]
    assert downloads[0]["clip_id"] == "1.1"
    assert "First" in downloads[0]["overlay"]
    assert "Subscribe to Black Reel News" in downloads[0]["description"]
    assert "One?" in downloads[0]["comment_question"]


def test_new_project_resets_desk_and_clears_working_files(tmp_path: Path):
    test_desk_loads_existing_manifests_from_the_project_root(tmp_path)
    desk = Desk(tmp_path)
    (tmp_path / "transcript.txt").write_text("lines\n", encoding="utf-8")
    (tmp_path / "broll").mkdir(exist_ok=True)
    (tmp_path / "broll" / "4.1.txt").write_text("shots\n", encoding="utf-8")

    desk.new_project()

    assert desk.step == "idle"
    assert desk.url == ""
    assert desk.top == []
    assert desk.candidates == []
    assert not (tmp_path / "top_5_manifest.txt").exists()
    assert not (tmp_path / "candidates_manifest.txt").exists()
    assert not (tmp_path / "transcript.txt").exists()
    assert not (tmp_path / "broll" / "4.1.txt").exists()
    assert (tmp_path / "archive" / "2026-11-17_tc.txt").is_file()
    snap = desk.snapshot()
    assert snap["step"] == "idle"
    assert snap["top5"] == []
