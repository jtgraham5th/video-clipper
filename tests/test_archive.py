import json
from pathlib import Path

import pytest

from pipeline.archive import (
    abbreviate_channel,
    archive_manifest,
    clear_working_project,
    reset_working_project,
    show_date,
)
from pipeline.checks import CheckError


def test_channel_abbreviation_drops_the_article():
    assert abbreviate_channel("The Joy Reid Show") == "jrs"
    assert abbreviate_channel("Black Reel News") == "brn"
    assert show_date("20261112") == "2026-11-12"


def test_archive_names_the_manifest_from_the_saved_show(tmp_path: Path):
    manifest = tmp_path / "top_5_manifest.txt"
    manifest.write_text("## Batch 2\nclip\n", encoding="utf-8")
    (tmp_path / "source.json").write_text(
        json.dumps(
            {
                "url": "https://www.youtube.com/watch?v=EFqxitlOMrU",
                "video_id": "EFqxitlOMrU",
                "channel": "The Joy Reid Show",
                "upload_date": "20261112",
            }
        ),
        encoding="utf-8",
    )
    archived = archive_manifest(tmp_path)
    assert archived == tmp_path / "archive" / "2026-11-12_jrs.txt"
    assert archived.read_text(encoding="utf-8") == manifest.read_text(encoding="utf-8")
    assert manifest.is_file()
    again = archive_manifest(tmp_path)
    assert again == archived
    assert list((tmp_path / "archive").glob("*.txt")) == [archived]


def test_archive_uses_the_cached_video_when_no_sidecar_exists(tmp_path: Path):
    (tmp_path / "top_5_manifest.txt").write_text("clip\n", encoding="utf-8")
    cache = tmp_path / "clips" / "raw" / ".cache"
    cache.mkdir(parents=True)
    (cache / "show.info.json").write_text(
        json.dumps(
            {
                "id": "EFqxitlOMrU",
                "webpage_url": "https://www.youtube.com/watch?v=EFqxitlOMrU",
                "channel": "The Joy Reid Show",
                "upload_date": "20261112",
            }
        ),
        encoding="utf-8",
    )
    archived = archive_manifest(tmp_path)
    assert archived is not None
    assert archived.name == "2026-11-12_jrs.txt"


def test_archive_adds_a_suffix_when_the_show_was_already_filed(tmp_path: Path):
    (tmp_path / "source.json").write_text(
        json.dumps({"channel": "The Joy Reid Show", "upload_date": "20261112", "url": "", "video_id": ""}),
        encoding="utf-8",
    )
    manifest = tmp_path / "top_5_manifest.txt"
    manifest.write_text("first\n", encoding="utf-8")
    archive_manifest(tmp_path)
    manifest.write_text("second\n", encoding="utf-8")
    archived = archive_manifest(tmp_path)
    assert archived is not None
    assert archived.name == "2026-11-12_jrs-2.txt"
    assert archived.read_text(encoding="utf-8") == "second\n"


def test_archive_refuses_a_manifest_with_no_show_identity(tmp_path: Path):
    (tmp_path / "top_5_manifest.txt").write_text("clip\n", encoding="utf-8")
    with pytest.raises(CheckError, match="channel"):
        archive_manifest(tmp_path)


def test_clear_working_project_keeps_archive(tmp_path: Path):
    (tmp_path / "top_5_manifest.txt").write_text("top\n", encoding="utf-8")
    (tmp_path / "candidates_manifest.txt").write_text("cands\n", encoding="utf-8")
    (tmp_path / "batches.json").write_text("[]\n", encoding="utf-8")
    (tmp_path / "transcript.txt").write_text("[00:00:00] hi\n", encoding="utf-8")
    (tmp_path / "source.json").write_text("{}", encoding="utf-8")
    (tmp_path / "pending_source.json").write_text("{}", encoding="utf-8")
    (tmp_path / "source-transcript.en.vtt").write_text("WEBVTT\n", encoding="utf-8")
    (tmp_path / "candidates").mkdir()
    (tmp_path / "candidates" / "batch-1.txt").write_text("batch\n", encoding="utf-8")
    (tmp_path / "broll").mkdir()
    (tmp_path / "broll" / "1.7.txt").write_text("shots\n", encoding="utf-8")
    raw = tmp_path / "clips" / "raw"
    finished = tmp_path / "clips" / "finished"
    raw.mkdir(parents=True)
    finished.mkdir(parents=True)
    (raw / "01_1.1_clip.mp4").write_bytes(b"raw")
    (finished / "01_1.1_clip.mp4").write_bytes(b"done")
    archive = tmp_path / "archive"
    archive.mkdir()
    kept = archive / "2026-11-12_jrs.txt"
    kept.write_text("saved\n", encoding="utf-8")

    removed = clear_working_project(tmp_path)

    assert "top_5_manifest.txt" in removed
    assert not (tmp_path / "top_5_manifest.txt").exists()
    assert not (tmp_path / "candidates" / "batch-1.txt").exists()
    assert not (tmp_path / "broll" / "1.7.txt").exists()
    assert not (raw / "01_1.1_clip.mp4").exists()
    assert not (finished / "01_1.1_clip.mp4").exists()
    assert (tmp_path / "candidates").is_dir()
    assert (tmp_path / "broll").is_dir()
    assert kept.read_text(encoding="utf-8") == "saved\n"


def test_reset_working_project_archives_then_clears(tmp_path: Path):
    (tmp_path / "top_5_manifest.txt").write_text("top\n", encoding="utf-8")
    (tmp_path / "source.json").write_text(
        json.dumps(
            {
                "url": "https://www.youtube.com/watch?v=example",
                "video_id": "example",
                "channel": "The Joy Reid Show",
                "upload_date": "20261117",
            }
        ),
        encoding="utf-8",
    )
    (tmp_path / "transcript.txt").write_text("lines\n", encoding="utf-8")

    result = reset_working_project(tmp_path)

    assert result["archived"] == "archive/2026-11-17_jrs.txt"
    assert (tmp_path / "archive" / "2026-11-17_jrs.txt").read_text(encoding="utf-8") == "top\n"
    assert not (tmp_path / "top_5_manifest.txt").exists()
    assert not (tmp_path / "transcript.txt").exists()
    assert not (tmp_path / "source.json").exists()
