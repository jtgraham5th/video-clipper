"""Keep the previous top-five manifest when a new show starts."""

from __future__ import annotations

import json
import re
import shutil
from pathlib import Path

from pipeline.checks import CheckError

_SKIP = {"a", "an", "and", "for", "of", "the"}
_DATE = re.compile(r"^\d{8}$")

_ROOT_FILES = (
    "top_5_manifest.txt",
    "candidates_manifest.txt",
    "batches.json",
    "transcript.txt",
    "source.json",
    "pending_source.json",
)
_CLEAR_DIRS = (
    "candidates",
    "broll",
    "clips/raw",
    "clips/finished",
)


def archive_manifest(root: Path) -> Path | None:
    """Copy top_5_manifest.txt to archive/YYYY-MM-DD_channel.txt when it exists."""
    manifest = root / "top_5_manifest.txt"
    if not manifest.is_file() or not manifest.read_text(encoding="utf-8").strip():
        print_archive("No top_5_manifest.txt to archive.")
        return None
    source = load_source(root)
    folder = root / "archive"
    folder.mkdir(parents=True, exist_ok=True)
    destination = _available(folder / f"{source['date']}_{source['abbrev']}.txt", manifest)
    if destination.is_file() and destination.read_bytes() == manifest.read_bytes():
        print_archive(f"Already archived at {destination.relative_to(root)}.")
        return destination
    destination.write_bytes(manifest.read_bytes())
    print_archive(f"Archived {manifest.name} to {destination.relative_to(root)}.")
    return destination


def clear_working_project(root: Path) -> list[str]:
    """Delete in-progress clipper files. Leaves archive/ alone."""
    removed: list[str] = []
    for name in _ROOT_FILES:
        path = root / name
        if path.is_file():
            path.unlink()
            removed.append(name)
    for path in sorted(root.glob("source-transcript*.vtt")):
        path.unlink()
        removed.append(path.name)
    for relative in _CLEAR_DIRS:
        folder = root / relative
        if not folder.exists():
            continue
        shutil.rmtree(folder)
        removed.append(relative.rstrip("/") + "/")
        folder.mkdir(parents=True, exist_ok=True)
    return removed


def reset_working_project(root: Path) -> dict[str, object]:
    """Archive the current top 5 when possible, then clear working project files."""
    archived: Path | None = None
    archive_note = ""
    try:
        archived = archive_manifest(root)
    except CheckError as exc:
        archive_note = str(exc)
        print_archive(archive_note)
    removed = clear_working_project(root)
    return {
        "archived": str(archived.relative_to(root)) if archived else None,
        "archive_note": archive_note,
        "removed": removed,
    }


def load_source(root: Path) -> dict[str, str]:
    """The show date and channel abbreviation for the manifest on disk."""
    sidecar = root / "source.json"
    if sidecar.is_file():
        return _checked(json.loads(sidecar.read_text(encoding="utf-8")))
    caches = sorted((root / "clips" / "raw" / ".cache").glob("*.info.json"), key=lambda path: path.stat().st_mtime)
    if caches:
        info = json.loads(caches[-1].read_text(encoding="utf-8"))
        return _checked(
            {
                "url": info.get("webpage_url") or "",
                "video_id": info.get("id") or "",
                "channel": info.get("channel") or info.get("uploader") or "",
                "upload_date": info.get("upload_date") or "",
            }
        )
    raise CheckError(
        "Cannot archive top_5_manifest.txt without the show date and channel. "
        "Expected source.json or clips/raw/.cache/*.info.json."
    )


def remember_source(root: Path) -> None:
    """The manifest now belongs to the video whose captions were just downloaded."""
    pending = root / "pending_source.json"
    if pending.is_file():
        (root / "source.json").write_text(pending.read_text(encoding="utf-8"), encoding="utf-8")
        pending.unlink()


def write_pending_source(root: Path, url: str, video_id: str, upload_date: str, channel: str) -> None:
    payload = _checked(
        {"url": url, "video_id": video_id, "channel": channel, "upload_date": upload_date}
    )
    (root / "pending_source.json").write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")


def abbreviate_channel(channel: str) -> str:
    words = re.findall(r"[A-Za-z0-9]+", channel)
    significant = [word for word in words if word.lower() not in _SKIP] or words
    if not significant:
        raise CheckError("The channel name is missing, so the archive file cannot be named.")
    if len(significant) == 1:
        return significant[0][:4].lower()
    return "".join(word[0] for word in significant).lower()


def show_date(upload_date: str) -> str:
    if _DATE.match(upload_date or "") is None:
        raise CheckError(f"The show date {upload_date!r} is not YYYYMMDD.")
    return f"{upload_date[:4]}-{upload_date[4:6]}-{upload_date[6:]}"


def print_archive(message: str) -> None:
    import sys

    print(message, file=sys.stderr)


def _checked(payload: object) -> dict[str, str]:
    if not isinstance(payload, dict):
        raise CheckError("source.json must be an object with channel and upload_date.")
    channel = str(payload.get("channel") or "").strip()
    upload_date = str(payload.get("upload_date") or "").strip()
    return {
        "url": str(payload.get("url") or ""),
        "video_id": str(payload.get("video_id") or ""),
        "channel": channel,
        "upload_date": upload_date,
        "date": show_date(upload_date),
        "abbrev": abbreviate_channel(channel),
    }


def _available(path: Path, manifest: Path) -> Path:
    data = manifest.read_bytes()
    if not path.exists() or path.read_bytes() == data:
        return path
    stem, suffix = path.stem, path.suffix
    number = 2
    while True:
        candidate = path.with_name(f"{stem}-{number}{suffix}")
        if not candidate.exists() or candidate.read_bytes() == data:
            return candidate
        number += 1
