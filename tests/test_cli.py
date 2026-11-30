import json

import pytest

from pipeline.cli import main


def test_dry_run_lists_phases_without_a_key(capsys: pytest.CaptureFixture[str]):
    with pytest.raises(SystemExit) as exc:
        main(["https://www.youtube.com/watch?v=EFqxitlOMrU", "--dry-run"])
    assert exc.value.code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["phases"][0] == "archive"
    assert "archivist" in payload["phases"]
    assert payload["phases"][-1] == "slice"


def test_missing_api_key_exits_before_download(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]):
    monkeypatch.delenv("CURSOR_API_KEY", raising=False)
    with pytest.raises(SystemExit) as exc:
        main(["https://www.youtube.com/watch?v=EFqxitlOMrU"])
    assert exc.value.code == 1
    assert "CURSOR_API_KEY" in capsys.readouterr().err


def test_dry_run_can_start_at_the_ranker(capsys: pytest.CaptureFixture[str]):
    with pytest.raises(SystemExit) as exc:
        main(["https://www.youtube.com/watch?v=EFqxitlOMrU", "--from", "ranker", "--dry-run"])
    assert exc.value.code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["phases"] == ["ranker", "broll", "slice"]


def test_through_ranker_dry_run_stops_before_broll(capsys: pytest.CaptureFixture[str]):
    with pytest.raises(SystemExit) as exc:
        main(["https://www.youtube.com/watch?v=EFqxitlOMrU", "--through", "ranker", "--dry-run"])
    assert exc.value.code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["through"] == "ranker"
    assert payload["phases"][0] == "archive"
    assert payload["phases"][-1] == "ranker"
    assert "broll" not in payload["phases"]
    assert "slice" not in payload["phases"]


def test_through_ranker_rejects_a_late_start():
    with pytest.raises(SystemExit, match="--through ranker"):
        main(["https://www.youtube.com/watch?v=EFqxitlOMrU", "--from", "broll", "--through", "ranker"])


def test_keep_clips_dry_run_stops_at_the_ranker(capsys: pytest.CaptureFixture[str]):
    with pytest.raises(SystemExit) as exc:
        main(
            [
                "https://www.youtube.com/watch?v=EFqxitlOMrU",
                "--from",
                "ranker",
                "--keep-clips",
                "--dry-run",
            ]
        )
    assert exc.value.code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["phases"] == ["ranker"]


def test_broll_dry_run_does_not_include_a_cut(capsys: pytest.CaptureFixture[str]):
    with pytest.raises(SystemExit) as exc:
        main(["https://www.youtube.com/watch?v=EFqxitlOMrU", "--from", "broll", "--dry-run"])
    assert exc.value.code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["phases"] == ["broll"]


def test_batch_rerun_starts_at_the_editors(capsys: pytest.CaptureFixture[str]):
    with pytest.raises(SystemExit) as exc:
        main(["https://www.youtube.com/watch?v=EFqxitlOMrU", "--batch", "2", "--dry-run"])
    assert exc.value.code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["start"] == "editors"
    assert payload["batch"] == 2
    assert payload["phases"][0] == "editors"


def test_batch_does_not_apply_to_the_ranker():
    with pytest.raises(SystemExit, match="--batch"):
        main(["https://www.youtube.com/watch?v=EFqxitlOMrU", "--from", "ranker", "--batch", "2"])


def test_wrapped_api_key_is_joined(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]):
    from pipeline.cli import _api_key

    monkeypatch.setenv("CURSOR_API_KEY", "crsr_abc\ndef")
    assert _api_key() == "crsr_abcdef"
    assert "cleaned key" in capsys.readouterr().err


def test_url_must_be_http():
    with pytest.raises(SystemExit, match="http"):
        main(["EFqxitlOMrU"])


def test_opus_dry_run_is_alone_and_needs_no_key(capsys: pytest.CaptureFixture[str]):
    with pytest.raises(SystemExit) as exc:
        main(["https://www.youtube.com/watch?v=EFqxitlOMrU", "--from", "opus", "--dry-run"])
    assert exc.value.code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["phases"] == ["opus"]


def test_opus_requires_its_own_key(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]):
    monkeypatch.delenv("OPUSCLIP_API_KEY", raising=False)
    monkeypatch.delenv("CURSOR_API_KEY", raising=False)
    with pytest.raises(SystemExit) as exc:
        main(["https://www.youtube.com/watch?v=EFqxitlOMrU", "--from", "opus"])
    assert exc.value.code == 1
    assert "OPUSCLIP_API_KEY" in capsys.readouterr().err


def test_opus_does_not_cut_clips(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]):
    monkeypatch.setenv("OPUSCLIP_API_KEY", "sk-test")

    def finish(root, *, api_key, clip_ids=None):
        assert api_key == "sk-test"
        assert clip_ids is None
        return [{"role": "opus", "status": "finished", "file": "clips/finished/one.mp4"}]

    def cut(*_args):
        raise AssertionError("opus must not cut clips")

    monkeypatch.setattr("pipeline.cli.finish_clips", finish)
    monkeypatch.setattr("pipeline.cli.cut_clips", cut)
    with pytest.raises(SystemExit) as exc:
        main(["https://www.youtube.com/watch?v=EFqxitlOMrU", "--from", "opus"])
    assert exc.value.code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["phases"][0]["file"] == "clips/finished/one.mp4"


def test_opus_passes_selected_clip_ids(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]):
    monkeypatch.setenv("OPUSCLIP_API_KEY", "sk-test")
    seen: dict[str, object] = {}

    def finish(root, *, api_key, clip_ids=None):
        seen["clip_ids"] = clip_ids
        return [{"role": "opus", "status": "finished", "file": "clips/finished/two.mp4"}]

    monkeypatch.setattr("pipeline.cli.finish_clips", finish)
    with pytest.raises(SystemExit) as exc:
        main(
            [
                "https://www.youtube.com/watch?v=EFqxitlOMrU",
                "--from",
                "opus",
                "--clips",
                "1.1,2.5",
            ]
        )
    assert exc.value.code == 0
    assert seen["clip_ids"] == ["1.1", "2.5"]
