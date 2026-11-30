"""Download English captions and turn them into a timestamped transcript."""

from __future__ import annotations

import html
import re
import subprocess
from pathlib import Path

from pipeline.archive import write_pending_source

CUE_TIME_RE = re.compile(
    r"^(?P<start>\d+:\d{2}:\d{2})(?:\.\d+)?\s+-->"
)
TAG_RE = re.compile(r"<[^>]+>")
LINE_RE = re.compile(r"^\[(?P<time>\d{2}:\d{2}:\d{2})\] (?P<text>.*)$")


def download_captions(url: str, root: Path, yt_dlp: list[str], extra: list[str]) -> Path:
    """Write source-transcript*.vtt into root and return the English caption file."""
    for stale in root.glob("source-transcript*.vtt"):
        stale.unlink()
    command = caption_command(url, root, yt_dlp, extra)
    completed = subprocess.run(command, cwd=root, check=False, stdout=subprocess.PIPE, text=True)
    if completed.returncode != 0:
        raise CaptionError(f"yt-dlp exited {completed.returncode} while writing captions.")
    _save_source(root, url, completed.stdout or "")
    try:
        return find_captions(root)
    except CaptionError:
        raise CaptionError("yt-dlp finished without writing an English .vtt caption file.") from None


def caption_command(url: str, root: Path, yt_dlp: list[str], extra: list[str]) -> list[str]:
    """Request uploaded English subtitles and automatic captions."""
    return [
        *yt_dlp,
        "-o",
        str(root / "source-transcript.%(ext)s"),
        "--write-subs",
        "--write-auto-subs",
        "--sub-format",
        "vtt",
        "--sub-langs",
        "en-orig,en",
        "--extractor-args",
        "youtube:skip=translated_subs",
        "--skip-download",
        "--no-playlist",
        "--print",
        "%(id)s\t%(upload_date)s\t%(channel)s",
        "--no-simulate",
        *extra,
        url,
    ]


def _save_source(root: Path, url: str, printed: str) -> None:
    match = None
    for line in printed.splitlines():
        parts = line.split("\t")
        if len(parts) == 3 and re.fullmatch(r"\d{8}", parts[1]):
            match = parts
    if match is None:
        return
    video_id, upload_date, channel = match
    write_pending_source(root, url, video_id, upload_date, channel.strip())


def find_captions(root: Path) -> Path:
    captions = _prefer_english(sorted(root.glob("source-transcript*.vtt")))
    if captions is None:
        raise CaptionError(
            "No source-transcript .vtt file. Run from the captions step to download one."
        )
    return captions


def write_transcript(captions: Path, root: Path) -> Path:
    path = root / "transcript.txt"
    path.write_text(transcript_from_vtt(captions.read_text(encoding="utf-8")), encoding="utf-8")
    return path


def transcript_from_vtt(vtt: str) -> str:
    """Keep one line per new caption, prefixed with the cue start time."""
    lines: list[str] = []
    previous = ""
    for start, text in _cues(vtt):
        if text == previous:
            continue
        previous = text
        lines.append(f"[{_clock(start)}] {text}")
    if not lines:
        raise CaptionError("The caption file has no spoken lines.")
    return "\n".join(lines) + "\n"


def read_transcript(path: Path) -> list[tuple[int, str]]:
    rows: list[tuple[int, str]] = []
    for raw in path.read_text(encoding="utf-8").splitlines():
        match = LINE_RE.match(raw.strip())
        if match is None:
            continue
        rows.append((_seconds(match.group("time")), match.group("text")))
    if not rows:
        raise CaptionError(f"{path} has no [HH:MM:SS] lines.")
    return rows


def excerpt(rows: list[tuple[int, str]], start: str, end: str, *, last: bool) -> str:
    start_seconds = _seconds(start)
    end_seconds = _seconds(end)
    selected = [
        f"[{_clock(mark)}] {text}"
        for mark, text in rows
        if start_seconds <= mark <= end_seconds
        if last or mark < end_seconds
    ]
    return "\n".join(selected)


class CaptionError(Exception):
    """Captions could not be downloaded or read."""


def _cues(vtt: str) -> list[tuple[int, str]]:
    cues: list[tuple[int, str]] = []
    for block in re.split(r"\n\s*\n", vtt.replace("\r\n", "\n").replace("\r", "\n")):
        times = ""
        text_lines: list[str] = []
        for line in block.splitlines():
            if CUE_TIME_RE.match(line.strip()):
                times = line.strip()
                text_lines = []
                continue
            if times:
                text_lines.append(line)
        if not times:
            continue
        text = _plain(" ".join(text_lines))
        if text:
            cues.append((_seconds(CUE_TIME_RE.match(times).group("start")), text))
    return cues


def _plain(text: str) -> str:
    text = TAG_RE.sub("", text)
    text = html.unescape(text)
    return re.sub(r"\s+", " ", text).strip()


def _seconds(value: str) -> int:
    hours, minutes, seconds = (int(part) for part in value.split(":"))
    return hours * 3600 + minutes * 60 + seconds


def _clock(total: int) -> str:
    hours, remainder = divmod(total, 3600)
    minutes, seconds = divmod(remainder, 60)
    return f"{hours:02d}:{minutes:02d}:{seconds:02d}"


def _prefer_english(paths: list[Path]) -> Path | None:
    for path in paths:
        if path.name.endswith(".en.vtt"):
            return path
    return paths[0] if paths else None
