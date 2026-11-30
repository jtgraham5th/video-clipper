"""Parse yt-dlp and slice_manifest progress lines for the desk."""

from __future__ import annotations

import re
from typing import Any

_CLIP = re.compile(
    r"^\[(?P<position>\d+)/(?P<total>\d+)\]\s+(?P<clip_id>\S+)\s+(?P<title>.+?)\s+\("
)
_PERCENT = re.compile(
    r"\[download\]\s+(?P<percent>\d+(?:\.\d+)?)%|"
    r"(?P<percent2>\d+(?:\.\d+)?)%\s+of\b|"
    r"download\s+(?P<percent3>\d+(?:\.\d+)?)%",
    re.I,
)
_SAVED = re.compile(r"^saved\s+(?P<path>clips/finished/\S+)", re.I)
_UPLOADING = re.compile(r"^uploading\s+(?P<name>\S+\.mp4)", re.I)
_PROJECT = re.compile(r"^project\s+(?P<project_id>\S+)\s+for\s+(?P<name>\S+\.mp4)", re.I)


def parse_progress_line(line: str) -> dict[str, Any] | None:
    """Turn one stderr/stdout line into a desk event, or None."""
    text = line.strip()
    if not text:
        return None
    clip = _CLIP.match(text)
    if clip:
        return {
            "type": "clip_start",
            "position": int(clip.group("position")),
            "total": int(clip.group("total")),
            "clip_id": clip.group("clip_id"),
            "title": clip.group("title").strip(),
            "percent": 0.0,
        }
    percent = _PERCENT.search(text)
    if percent:
        value = percent.group("percent") or percent.group("percent2") or percent.group("percent3")
        return {"type": "clip_progress", "percent": float(value)}
    saved = _SAVED.match(text)
    if saved:
        return {"type": "opus_saved", "file": saved.group("path")}
    uploading = _UPLOADING.match(text)
    if uploading:
        return {"type": "opus_upload", "file": uploading.group("name"), "percent": 0.0}
    project = _PROJECT.match(text)
    if project:
        return {
            "type": "opus_project",
            "project_id": project.group("project_id"),
            "file": project.group("name"),
        }
    return None
