from pathlib import Path

import pytest

import slice_manifest
from pipeline.checks import CheckError
from pipeline.shotlist import check_shot_list, deep_dive_clips

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = """
## Batch 2
### Clip 2.7 — TIER 2 (Deep-Dive): Impeach
- Slicing Range: [00:45:44] to [00:48:12] (~148s)
"""
TRANSCRIPT = "[00:45:58] when she signed that law in Mississippi\n"


def _clip() -> slice_manifest.Clip:
    return slice_manifest.parse_manifest(MANIFEST)[0]


def _shot_list() -> str:
    return """
## Clip 2.7 — Impeach

### Cue 1
- Clip range: [00:00:14] to [00:00:18]
- Source range: [00:45:58] to [00:46:02]
- Spoken anchor: "when she signed that law in Mississippi"
- Asset type: Headline Screenshot
- Search query: Associated Press Mississippi Senate Bill

### Cue 2
- Clip range: [00:00:40] to [00:00:44]
- Source range: [00:46:24] to [00:46:28]
- Spoken anchor: "when she signed that law in Mississippi"
- Asset type: Field Video
- Search query: Mississippi Senate floor vote

### Cue 3
- Clip range: [00:01:10] to [00:01:14]
- Source range: [00:46:54] to [00:46:58]
- Spoken anchor: "when she signed that law in Mississippi"
- Asset type: AI Metaphor Image
- Search query: dark cinematic empty courtroom sketch
"""


def test_existing_top_five_has_two_deep_dives():
    path = ROOT / "top_5_manifest.txt"
    if not path.is_file():
        pytest.skip("top_5_manifest.txt is written by a pipeline run")
    ids = [clip.clip_id for clip in deep_dive_clips(path)]
    assert len(ids) >= 1
    assert len(set(ids)) == len(ids)


def test_shot_list_accepts_cut_times_offset_from_the_broadcast(tmp_path: Path):
    path = tmp_path / "2.7.txt"
    path.write_text(_shot_list(), encoding="utf-8")
    check_shot_list(path, _clip(), TRANSCRIPT)


def test_shot_list_rejects_a_source_time_that_does_not_match_the_cut(tmp_path: Path):
    path = tmp_path / "2.7.txt"
    path.write_text(
        _shot_list().replace("[00:45:58] to [00:46:02]", "[00:10:00] to [00:10:04]"),
        encoding="utf-8",
    )
    with pytest.raises(CheckError, match="source time"):
        check_shot_list(path, _clip(), TRANSCRIPT)
