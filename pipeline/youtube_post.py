"""YouTube Data API helpers for the desk Post view."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

from pipeline.review import ClipBlock, read_blocks

VIDEO_EXTENSIONS = {".mp4", ".mov", ".m4v", ".webm"}
SCOPES = (
    "https://www.googleapis.com/auth/youtube.upload",
    "https://www.googleapis.com/auth/youtube.force-ssl",
)
DEFAULT_CATEGORY_ID = "22"  # People & Blogs
CLIENT_SECRET_ENV = "YOUTUBE_CLIENT_SECRETS"
TOKEN_NAME = ".youtube_token.json"
POST_DIR_NAME = ".post_dir"
SHORTS_MAX_SECONDS = 180
SHORTS_TAG = "#Shorts"
TITLE_MAX_LEN = 100
_FFMPEG_DURATION_RE = re.compile(
    r"Duration:\s*(?P<h>\d+):(?P<m>\d+):(?P<s>\d+(?:\.\d+)?)"
)
_FFMPEG_VIDEO_SIZE_RE = re.compile(
    r"Stream #\d+:\d+.*Video:.*?(\d{2,5})x(\d{2,5})",
    re.I,
)
_WORD_RE = re.compile(r"[a-z0-9]+")
_STOPWORDS = frozenset(
    {
        "a",
        "an",
        "and",
        "as",
        "at",
        "for",
        "from",
        "in",
        "into",
        "is",
        "of",
        "on",
        "or",
        "over",
        "the",
        "to",
        "vs",
        "with",
    }
)
# Filename must cover at least this share of overlay/title words to soft-match.
WORD_MATCH_THRESHOLD = 0.5


class YouTubePostError(RuntimeError):
    """OAuth or YouTube upload/comment failed."""


def client_secrets_path(root: Path) -> Path:
    override = os.environ.get(CLIENT_SECRET_ENV, "").strip()
    if override:
        return Path(override).expanduser()
    return root / "client_secret.json"


def token_path(root: Path) -> Path:
    return root / TOKEN_NAME


def post_dir_path(root: Path) -> Path:
    return root / POST_DIR_NAME


def load_post_dir(root: Path) -> str:
    path = post_dir_path(root)
    if not path.is_file():
        return ""
    return path.read_text(encoding="utf-8").strip()


def save_post_dir(root: Path, directory: str) -> str:
    cleaned = str(Path(directory).expanduser())
    post_dir_path(root).write_text(cleaned + "\n", encoding="utf-8")
    return cleaned


def pick_directory(*, initial: str = "") -> str:
    """Open a native folder dialog and return an absolute path.

    Browser file inputs cannot expose absolute paths; the local desk uses
    the OS picker instead (osascript on macOS, tkinter elsewhere).
    """
    start = ""
    if initial:
        candidate = Path(initial).expanduser()
        if candidate.is_dir():
            start = str(candidate.resolve())
    if sys.platform == "darwin":
        chosen = _pick_directory_osascript(start)
    else:
        chosen = _pick_directory_tkinter(start)
    if not chosen:
        raise YouTubePostError("Folder selection was cancelled.")
    path = Path(chosen).expanduser()
    if not path.is_dir():
        raise YouTubePostError(f"Directory not found: {path}")
    return str(path.resolve())


def _pick_directory_osascript(initial: str) -> str:
    lines = ['set theFolder to choose folder with prompt "Choose finished clips folder"']
    if initial:
        escaped = initial.replace("\\", "\\\\").replace('"', '\\"')
        lines.insert(
            0,
            f'set defaultFolder to POSIX file "{escaped}" as alias',
        )
        lines[1] = (
            'set theFolder to choose folder with prompt "Choose finished clips folder" '
            "default location defaultFolder"
        )
    lines.append("POSIX path of theFolder")
    script = "\n".join(lines)
    result = subprocess.run(
        ["osascript", "-e", script],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        err = (result.stderr or result.stdout or "").strip()
        if "User canceled" in err or result.returncode == 1:
            return ""
        raise YouTubePostError(err or "Could not open the macOS folder picker.")
    return result.stdout.strip().rstrip("/")


def _pick_directory_tkinter(initial: str) -> str:
    # Run in a short-lived process so Tk is not tied to the request thread.
    code = (
        "import sys\n"
        "from tkinter import Tk, filedialog\n"
        "root = Tk()\n"
        "root.withdraw()\n"
        "root.attributes('-topmost', True)\n"
        f"path = filedialog.askdirectory(initialdir={initial!r} or None)\n"
        "print(path or '')\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        err = (result.stderr or "").strip()
        raise YouTubePostError(err or "Could not open the folder picker.")
    return result.stdout.strip()


def auth_status(root: Path) -> dict[str, Any]:
    secrets = client_secrets_path(root)
    token = token_path(root)
    return {
        "client_secret": secrets.is_file(),
        "client_secret_path": str(secrets),
        "authorized": token.is_file(),
        "token_path": str(token),
    }


def match_clip_id(filename: str, clip_ids: list[str]) -> str | None:
    """Return the clip id embedded as _{id}_ in a filename, if any."""
    name = Path(filename).name
    ordered = sorted({clip_id for clip_id in clip_ids if clip_id}, key=len, reverse=True)
    for clip_id in ordered:
        if f"_{clip_id}_" in name:
            return clip_id
    return None


def _significant_words(text: str) -> set[str]:
    words = _WORD_RE.findall(text.lower())
    return {word for word in words if len(word) >= 3 and word not in _STOPWORDS}


def _block_match_words(block: ClipBlock) -> set[str]:
    overlay = block.fields.get("Top-of-Screen Context Overlay", "")
    return _significant_words(f"{overlay} {block.title}")


def word_match_score(filename: str, block: ClipBlock) -> float:
    """Share of manifest overlay/title words found in the filename stem."""
    manifest_words = _block_match_words(block)
    if not manifest_words:
        return 0.0
    name_words = _significant_words(Path(filename).stem)
    if not name_words:
        return 0.0
    return len(manifest_words & name_words) / len(manifest_words)


def match_manifest_block(filename: str, blocks: list[ClipBlock]) -> ClipBlock | None:
    """Match by clip id in the name, else by most overlay/title words covered."""
    by_id = {block.clip_id: block for block in blocks}
    clip_id = match_clip_id(filename, list(by_id))
    if clip_id and clip_id in by_id:
        return by_id[clip_id]
    best: ClipBlock | None = None
    best_score = 0.0
    for block in blocks:
        score = word_match_score(filename, block)
        if score >= WORD_MATCH_THRESHOLD and score > best_score:
            best = block
            best_score = score
    return best


def _created_sort_key(path: Path) -> tuple[float, str]:
    stat = path.stat()
    created = getattr(stat, "st_birthtime", None)
    if created is None:
        created = stat.st_mtime
    # Newest first; stable tie-break on name.
    return (-float(created), path.name.lower())


def list_post_videos(directory: str | Path, blocks: list[ClipBlock]) -> list[dict[str, Any]]:
    folder = Path(directory).expanduser()
    if not folder.is_dir():
        raise YouTubePostError(f"Directory not found: {folder}")
    videos: list[dict[str, Any]] = []
    paths = [
        path
        for path in folder.iterdir()
        if path.is_file() and path.suffix.lower() in VIDEO_EXTENSIONS
    ]
    for path in sorted(paths, key=_created_sort_key):
        block = match_manifest_block(path.name, blocks)
        data = block.as_dict() if block else {}
        videos.append(
            {
                "name": path.name,
                "path": str(path.resolve()),
                "clip_id": block.clip_id if block else "",
                "matched": bool(block),
                "title": str(data.get("overlay") or ""),
                "description": str(data.get("description") or ""),
                "comment": str(data.get("comment_question") or ""),
            }
        )
    return videos


def list_post_videos_from_manifest(root: Path, directory: str | Path) -> list[dict[str, Any]]:
    blocks = read_blocks(root / "top_5_manifest.txt")
    return list_post_videos(directory, blocks)


def resolve_media_path(directory: str | Path, video_path: str | Path) -> Path:
    """Ensure video_path is a real file inside the selected directory."""
    folder = Path(directory).expanduser().resolve()
    target = Path(video_path).expanduser().resolve()
    if not folder.is_dir():
        raise YouTubePostError(f"Directory not found: {folder}")
    if not target.is_file():
        raise YouTubePostError(f"Video not found: {target}")
    try:
        target.relative_to(folder)
    except ValueError as exc:
        raise YouTubePostError("Video must be inside the selected directory.") from exc
    if target.suffix.lower() not in VIDEO_EXTENSIONS:
        raise YouTubePostError(f"Unsupported video type: {target.suffix}")
    return target


def get_credentials(root: Path, *, interactive: bool = False) -> Any:
    """Load or refresh OAuth credentials. When interactive, open a local browser flow."""
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials
    from google_auth_oauthlib.flow import InstalledAppFlow

    secrets = client_secrets_path(root)
    if not secrets.is_file():
        raise YouTubePostError(
            f"Missing OAuth client file at {secrets}. "
            f"Place client_secret.json in the project root or set {CLIENT_SECRET_ENV}."
        )
    token = token_path(root)
    creds: Credentials | None = None
    if token.is_file():
        creds = Credentials.from_authorized_user_file(str(token), list(SCOPES))
    if creds and creds.valid:
        return creds
    if creds and creds.expired and creds.refresh_token:
        creds.refresh(Request())
        token.write_text(creds.to_json(), encoding="utf-8")
        return creds
    if not interactive:
        raise YouTubePostError(
            "YouTube is not authorized yet. Use Connect YouTube in the Post view "
            "(sign in as the channel account)."
        )
    flow = InstalledAppFlow.from_client_secrets_file(str(secrets), list(SCOPES))
    creds = flow.run_local_server(port=0, prompt="consent")
    token.write_text(creds.to_json(), encoding="utf-8")
    return creds


def youtube_service(root: Path, *, interactive: bool = False) -> Any:
    from googleapiclient.discovery import build

    creds = get_credentials(root, interactive=interactive)
    return build("youtube", "v3", credentials=creds, cache_discovery=False)


def probe_video(path: Path) -> dict[str, float | int]:
    """Return width, height, and duration via ffprobe, or ffmpeg -i as fallback."""
    ffprobe = shutil.which("ffprobe")
    if ffprobe:
        return _probe_with_ffprobe(ffprobe, path)
    ffmpeg = shutil.which("ffmpeg")
    if ffmpeg:
        return _probe_with_ffmpeg(ffmpeg, path)
    raise YouTubePostError(
        "ffmpeg/ffprobe is required to verify Shorts eligibility. Install ffmpeg and retry."
    )


def _probe_with_ffprobe(ffprobe: str, path: Path) -> dict[str, float | int]:
    command = [
        ffprobe,
        "-v",
        "error",
        "-select_streams",
        "v:0",
        "-show_entries",
        "stream=width,height:format=duration",
        "-of",
        "json",
        str(path),
    ]
    result = subprocess.run(command, capture_output=True, text=True, check=False)
    if result.returncode != 0:
        err = (result.stderr or result.stdout or "").strip()
        raise YouTubePostError(err or f"ffprobe failed for {path.name}.")
    try:
        payload = json.loads(result.stdout or "{}")
    except json.JSONDecodeError as exc:
        raise YouTubePostError(f"ffprobe returned invalid JSON for {path.name}.") from exc
    streams = payload.get("streams") or []
    if not streams:
        raise YouTubePostError(f"No video stream found in {path.name}.")
    stream = streams[0]
    width = int(stream.get("width") or 0)
    height = int(stream.get("height") or 0)
    duration_raw = (payload.get("format") or {}).get("duration")
    try:
        duration = float(duration_raw or 0)
    except (TypeError, ValueError) as exc:
        raise YouTubePostError(f"Could not read duration for {path.name}.") from exc
    return _validated_probe(path, width, height, duration)


def _probe_with_ffmpeg(ffmpeg: str, path: Path) -> dict[str, float | int]:
    # Metadata-only: no output file. ffmpeg prints probe details on stderr.
    result = subprocess.run(
        [ffmpeg, "-hide_banner", "-i", str(path)],
        capture_output=True,
        text=True,
        check=False,
    )
    text = f"{result.stderr or ''}\n{result.stdout or ''}"
    duration_match = _FFMPEG_DURATION_RE.search(text)
    size_match = _FFMPEG_VIDEO_SIZE_RE.search(text)
    if not duration_match or not size_match:
        err = text.strip().splitlines()[-1] if text.strip() else ""
        raise YouTubePostError(
            err or f"ffmpeg could not read dimensions/duration for {path.name}."
        )
    duration = (
        int(duration_match.group("h")) * 3600
        + int(duration_match.group("m")) * 60
        + float(duration_match.group("s"))
    )
    width = int(size_match.group(1))
    height = int(size_match.group(2))
    return _validated_probe(path, width, height, duration)


def _validated_probe(
    path: Path, width: int, height: int, duration: float
) -> dict[str, float | int]:
    if width <= 0 or height <= 0 or duration <= 0:
        raise YouTubePostError(f"Could not read dimensions/duration for {path.name}.")
    return {"width": width, "height": height, "duration": duration}


def shorts_eligible(width: int, height: int, duration: float) -> bool:
    """YouTube Shorts: square/vertical and at most three minutes."""
    return height >= width and duration <= SHORTS_MAX_SECONDS + 0.5


def require_shorts_video(path: Path) -> dict[str, float | int]:
    info = probe_video(path)
    width = int(info["width"])
    height = int(info["height"])
    duration = float(info["duration"])
    if shorts_eligible(width, height, duration):
        return info
    orientation = "vertical/square" if height >= width else "landscape"
    raise YouTubePostError(
        f"{path.name} is not Shorts-eligible ({width}x{height}, {duration:.1f}s, {orientation}). "
        "YouTube only classifies square or vertical videos up to 3 minutes as Shorts. "
        "Export a vertical 9:16 clip and try again."
    )


def shorts_title(title: str) -> str:
    cleaned = title.strip()
    if not cleaned:
        raise YouTubePostError("Title is required.")
    if re.search(r"#shorts\b", cleaned, re.I):
        return cleaned[:TITLE_MAX_LEN]
    suffix = f" {SHORTS_TAG}"
    room = TITLE_MAX_LEN - len(suffix)
    if room < 1:
        return SHORTS_TAG[:TITLE_MAX_LEN]
    base = cleaned[:room].rstrip(" -–—|")
    return f"{base}{suffix}"


def shorts_description(description: str) -> str:
    text = (description or "").strip()
    if re.search(r"#shorts\b", text, re.I):
        return text
    if not text:
        return SHORTS_TAG
    return f"{text}\n\n{SHORTS_TAG}"


def shorts_url(video_id: str) -> str:
    return f"https://www.youtube.com/shorts/{video_id}"


def upload_video(
    root: Path,
    *,
    path: str | Path,
    title: str,
    description: str,
    directory: str | Path | None = None,
    category_id: str = DEFAULT_CATEGORY_ID,
    service: Any | None = None,
    probe: bool = True,
) -> dict[str, str]:
    from googleapiclient.http import MediaFileUpload

    video = Path(path).expanduser()
    if directory:
        video = resolve_media_path(directory, video)
    elif not video.is_file():
        raise YouTubePostError(f"Video not found: {video}")
    if probe:
        require_shorts_video(video)
    cleaned_title = shorts_title(title)
    cleaned_description = shorts_description(description)
    yt = service or youtube_service(root, interactive=False)
    body = {
        "snippet": {
            "title": cleaned_title,
            "description": cleaned_description,
            "categoryId": category_id,
        },
        "status": {
            "privacyStatus": "public",
            "selfDeclaredMadeForKids": False,
        },
    }
    media = MediaFileUpload(str(video), chunksize=-1, resumable=True)
    request = yt.videos().insert(part="snippet,status", body=body, media_body=media)
    response = None
    while response is None:
        _status, response = request.next_chunk()
    video_id = str(response.get("id") or "")
    if not video_id:
        raise YouTubePostError("YouTube upload finished without a video id.")
    return {
        "video_id": video_id,
        "url": shorts_url(video_id),
    }


def post_comment(
    root: Path,
    *,
    video_id: str,
    text: str,
    service: Any | None = None,
) -> dict[str, str]:
    cleaned_id = video_id.strip()
    cleaned_text = text.strip()
    if not cleaned_id:
        raise YouTubePostError("video_id is required.")
    if not cleaned_text:
        raise YouTubePostError("Comment text is required.")
    yt = service or youtube_service(root, interactive=False)
    response = (
        yt.commentThreads()
        .insert(
            part="snippet",
            body={
                "snippet": {
                    "videoId": cleaned_id,
                    "topLevelComment": {
                        "snippet": {
                            "textOriginal": cleaned_text,
                        }
                    },
                }
            },
        )
        .execute()
    )
    comment_id = str(response.get("id") or "")
    if not comment_id:
        raise YouTubePostError("Comment insert finished without an id.")
    return {"comment_id": comment_id, "video_id": cleaned_id}
