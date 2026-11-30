from pipeline.progress import parse_progress_line


def test_clip_start_line():
    event = parse_progress_line(
        "[1/5] 3.4  Republican Mom — Accountability  (01:06:46 -> 01:07:32)"
    )
    assert event == {
        "type": "clip_start",
        "position": 1,
        "total": 5,
        "clip_id": "3.4",
        "title": "Republican Mom — Accountability",
        "percent": 0.0,
    }


def test_download_percent_line():
    event = parse_progress_line("[download]  45.2% of ~12.00MiB at  1.20MiB/s ETA 00:05")
    assert event == {"type": "clip_progress", "percent": 45.2}


def test_opus_saved_line():
    event = parse_progress_line("saved clips/finished/01_3.4_title.mp4")
    assert event == {"type": "opus_saved", "file": "clips/finished/01_3.4_title.mp4"}
