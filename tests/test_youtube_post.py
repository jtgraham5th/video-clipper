import time
from pathlib import Path

import pytest

from pipeline.review import ClipBlock
from pipeline.youtube_post import (
    YouTubePostError,
    archive_posted_video,
    list_post_videos,
    match_clip_id,
    match_manifest_block,
    pick_directory,
    post_comment,
    resolve_media_path,
    shorts_description,
    shorts_eligible,
    shorts_title,
    shorts_url,
    upload_video,
    word_match_score,
)


def test_pick_directory_uses_os_dialog(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    folder = tmp_path / "clips"
    folder.mkdir()

    def fake_pick(initial: str = "") -> str:
        return str(folder)

    monkeypatch.setattr("pipeline.youtube_post._pick_directory_osascript", fake_pick)
    monkeypatch.setattr("pipeline.youtube_post._pick_directory_tkinter", fake_pick)
    assert pick_directory() == str(folder.resolve())


def test_pick_directory_cancelled(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr("pipeline.youtube_post._pick_directory_osascript", lambda initial="": "")
    monkeypatch.setattr("pipeline.youtube_post._pick_directory_tkinter", lambda initial="": "")
    with pytest.raises(YouTubePostError, match="cancelled"):
        pick_directory()


def test_match_clip_id_prefers_filename_token():
    assert match_clip_id("03_1.7_ai-execs.mp4", ["1.7", "1"]) == "1.7"
    assert match_clip_id("clip.mp4", ["1.7"]) is None
    assert match_clip_id("01_2.5_title.mov", ["2.5", "5.1"]) == "2.5"


def test_word_match_covers_most_overlay_words():
    block = ClipBlock(
        clip_id="3.6",
        batch="3",
        tier="Deep-Dive",
        title="Dark Money Rules",
        fields={
            "Top-of-Screen Context Overlay": "Bakari confronts DNC over dark money debate access",
        },
    )
    score = word_match_score(
        "Bakari confronts DNC dark money debate access-final.mp4",
        block,
    )
    assert score >= 0.5
    matched = match_manifest_block(
        "Bakari confronts DNC dark money debate.mp4",
        [block],
    )
    assert matched is block
    assert match_manifest_block("totally unrelated clip.mp4", [block]) is None


def test_list_post_videos_filters_and_seeds_manifest_fields(tmp_path: Path):
    folder = tmp_path / "out"
    folder.mkdir()
    older = folder / "03_1.7_ai.mp4"
    newer = folder / "orphan.mov"
    older.write_bytes(b"video")
    time.sleep(0.05)
    newer.write_bytes(b"other")
    (folder / "notes.txt").write_text("skip", encoding="utf-8")
    blocks = [
        ClipBlock(
            clip_id="1.7",
            batch="1",
            tier="Micro",
            title="AI",
            fields={
                "Top-of-Screen Context Overlay": "Overlay title",
                "Description": "Desc here",
                "Comment Question": "Thoughts?",
            },
        )
    ]

    videos = list_post_videos(folder, blocks)

    assert [item["name"] for item in videos] == ["orphan.mov", "03_1.7_ai.mp4"]
    matched = videos[1]
    assert matched["matched"] is True
    assert matched["clip_id"] == "1.7"
    assert matched["title"] == "Overlay title"
    assert matched["description"] == "Desc here"
    assert matched["comment"] == "Thoughts?"
    assert videos[0]["matched"] is False
    assert videos[0]["title"] == ""


def test_list_post_videos_word_match_and_newest_first(tmp_path: Path):
    folder = tmp_path / "finished"
    folder.mkdir()
    first = folder / "old-clip.mp4"
    second = folder / "Bakari confronts DNC dark money debate access.mp4"
    first.write_bytes(b"a")
    time.sleep(0.05)
    second.write_bytes(b"b")
    block = ClipBlock(
        clip_id="3.6",
        batch="3",
        tier="Deep-Dive",
        title="Dark Money",
        fields={
            "Top-of-Screen Context Overlay": "Bakari confronts DNC over dark money debate access",
            "Description": "Desc",
            "Comment Question": "Q?",
        },
    )

    videos = list_post_videos(folder, [block])

    assert [item["name"] for item in videos] == [
        "Bakari confronts DNC dark money debate access.mp4",
        "old-clip.mp4",
    ]
    assert videos[0]["matched"] is True
    assert videos[0]["clip_id"] == "3.6"
    assert videos[0]["title"].startswith("Bakari")
    assert videos[1]["matched"] is False


def test_list_post_videos_empty_dir_message_path(tmp_path: Path):
    folder = tmp_path / "empty"
    folder.mkdir()
    assert list_post_videos(folder, []) == []
    with pytest.raises(YouTubePostError, match="Directory not found"):
        list_post_videos(tmp_path / "missing", [])


def test_resolve_media_path_requires_inside_directory(tmp_path: Path):
    folder = tmp_path / "clips"
    folder.mkdir()
    inside = folder / "a.mp4"
    inside.write_bytes(b"x")
    outside = tmp_path / "other.mp4"
    outside.write_bytes(b"y")
    assert resolve_media_path(folder, inside) == inside.resolve()
    with pytest.raises(YouTubePostError, match="inside the selected directory"):
        resolve_media_path(folder, outside)


def test_archive_posted_video_moves_file(tmp_path: Path):
    source_dir = tmp_path / "Clipping Clips"
    archive_dir = source_dir / "Archive"
    source_dir.mkdir()
    clip = source_dir / "posted.mp4"
    clip.write_bytes(b"clip")

    result = archive_posted_video(
        directory=source_dir,
        path=clip,
        archive_dir=archive_dir,
    )

    assert not clip.exists()
    dest = Path(result["path"])
    assert dest.is_file()
    assert dest.parent == archive_dir.resolve()
    assert dest.read_bytes() == b"clip"
    # Collision gets a numeric suffix.
    again = source_dir / "posted.mp4"
    again.write_bytes(b"two")
    second = archive_posted_video(
        directory=source_dir,
        path=again,
        archive_dir=archive_dir,
    )
    assert Path(second["path"]).name == "posted_2.mp4"


class FakeRequest:
    def __init__(self, payload):
        self.payload = payload
        self.calls = 0

    def next_chunk(self):
        self.calls += 1
        return None, self.payload


class FakeVideos:
    def __init__(self):
        self.body = None
        self.media = None

    def insert(self, part, body, media_body):
        self.body = body
        self.media = media_body
        return FakeRequest({"id": "abc123"})

    def list(self, part, id):
        return self

    def execute(self):
        return {
            "items": [
                {
                    "status": {"uploadStatus": "processed"},
                    "processingDetails": {"processingStatus": "succeeded"},
                }
            ]
        }


class FakeCommentThreads:
    def __init__(self):
        self.body = None

    def insert(self, part, body):
        self.body = body
        return self

    def execute(self):
        return {"id": "comment1"}


class FakeThumbnails:
    def __init__(self):
        self.video_id = None
        self.media = None

    def set(self, videoId, media_body):
        self.video_id = videoId
        self.media = media_body
        return self

    def execute(self):
        return {"items": [{"default": {"url": "https://example.com/thumb.jpg"}}]}


class FakeYouTube:
    def __init__(self):
        self._videos = FakeVideos()
        self._comments = FakeCommentThreads()
        self._thumbnails = FakeThumbnails()

    def videos(self):
        return self._videos

    def commentThreads(self):
        return self._comments

    def thumbnails(self):
        return self._thumbnails


def test_shorts_metadata_helpers():
    assert shorts_eligible(1080, 1920, 58.0) is True
    assert shorts_eligible(1920, 1080, 30.0) is False
    assert shorts_eligible(1080, 1920, 181.0) is False
    assert shorts_title("Hello") == "Hello #Shorts"
    assert shorts_title("Already #Shorts here") == "Already #Shorts here"
    assert shorts_description("Body") == "Body\n\n#Shorts"
    assert shorts_description("#Shorts already").lower().startswith("#shorts")
    assert shorts_url("abc123") == "https://www.youtube.com/shorts/abc123"


def test_probe_video_falls_back_to_ffmpeg(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    from pipeline import youtube_post

    video = tmp_path / "clip.mp4"
    video.write_bytes(b"data")

    class Result:
        returncode = 1
        stdout = ""
        stderr = (
            "Input #0, mov,mp4,m4a,3gp,3g2,mj2, from 'clip.mp4':\n"
            "  Duration: 00:01:02.50, start: 0.000000, bitrate: 1000 kb/s\n"
            "  Stream #0:0(und): Video: h264, 720x1280, 30 fps\n"
        )

    monkeypatch.setattr(youtube_post.shutil, "which", lambda name: "/usr/local/bin/ffmpeg" if name == "ffmpeg" else None)
    monkeypatch.setattr(
        youtube_post.subprocess,
        "run",
        lambda *args, **kwargs: Result(),
    )
    info = youtube_post.probe_video(video)
    assert info == {"width": 720, "height": 1280, "duration": 62.5}


def test_extract_thumbnail_uses_ffmpeg(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    from pipeline import youtube_post

    video = tmp_path / "clip.mp4"
    video.write_bytes(b"data")
    dest_holder = {}

    class Result:
        returncode = 0
        stdout = ""
        stderr = ""

    def fake_run(command, capture_output=True, text=True, check=False):
        dest = Path(command[-1])
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(b"jpeg")
        dest_holder["path"] = dest
        return Result()

    monkeypatch.setattr(youtube_post.shutil, "which", lambda name: "/usr/local/bin/ffmpeg")
    monkeypatch.setattr(youtube_post.subprocess, "run", fake_run)
    path = youtube_post.extract_thumbnail(tmp_path, video, at=1.0)
    assert path == dest_holder["path"]
    assert path.read_bytes() == b"jpeg"
    # Cached second call should not need ffmpeg if file exists.
    calls = {"n": 0}

    def blocked_run(*args, **kwargs):
        calls["n"] += 1
        raise AssertionError("should use cache")

    monkeypatch.setattr(youtube_post.subprocess, "run", blocked_run)
    again = youtube_post.extract_thumbnail(tmp_path, video, at=1.0)
    assert again == path
    assert calls["n"] == 0


def test_upload_video_uses_public_not_for_kids(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    video = tmp_path / "clip.mp4"
    video.write_bytes(b"data")
    thumb = tmp_path / "thumb.jpg"
    thumb.write_bytes(b"jpeg")
    service = FakeYouTube()
    monkeypatch.setattr(
        "pipeline.youtube_post.require_shorts_video",
        lambda path: {"width": 1080, "height": 1920, "duration": 45.0},
    )

    result = upload_video(
        tmp_path,
        path=video,
        title="Hello",
        description="Body",
        service=service,
        thumbnail=thumb,
    )

    assert result["video_id"] == "abc123"
    assert result["url"] == "https://www.youtube.com/shorts/abc123"
    assert result["thumbnail_set"] is True
    assert service._videos.body["status"]["privacyStatus"] == "public"
    assert service._videos.body["status"]["selfDeclaredMadeForKids"] is False
    assert service._videos.body["snippet"]["title"] == "Hello #Shorts"
    assert service._videos.body["snippet"]["description"] == "Body\n\n#Shorts"
    assert service._thumbnails.video_id == "abc123"


def test_post_comment_inserts_top_level(tmp_path: Path):
    service = FakeYouTube()
    result = post_comment(tmp_path, video_id="abc123", text="Thoughts?", service=service)
    assert result == {"comment_id": "comment1", "video_id": "abc123"}
    assert service._comments.body["snippet"]["videoId"] == "abc123"
    assert (
        service._comments.body["snippet"]["topLevelComment"]["snippet"]["textOriginal"]
        == "Thoughts?"
    )
