#!/usr/bin/env python3
"""Download manifest clip ranges from a video URL with yt-dlp.

The manifest this project writes looks like:

    ## Batch 1
    ### Clip 1.1 — TIER 1 (Micro): They'll Make Life Hell
    - Slicing Range: [00:08:04] to [00:09:17] (~73s)

A plain list of ranges also works. Each range is its own MP4:

    00:08:04 to 00:09:17 They'll Make Life Hell
"""

from __future__ import annotations

import argparse
import hashlib
import os
import re
import shlex
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path

INFO_TTL_SECONDS = 90 * 60
TIMESTAMP = r"\d{1,2}:\d{2}(?::\d{2}(?:\.\d+)?)?"
BATCH_RE = re.compile(r"^##\s*Batch\s+(?P<batch>\d+|Custom)\b", re.IGNORECASE)
HEADING_RE = re.compile(
    r"^###\s*Clip\s+(?P<clip_id>C\.\d+|\d+(?:\.\d+)?)(?:\s*[—–:\-]+\s*|\s+)(?P<rest>.+?)\s*$",
    re.IGNORECASE,
)
TIER_RE = re.compile(
    r"^TIER\s*(?P<tier>\d+)\s*\((?P<tier_name>[^)]+)\):\s*(?P<title>.+)$",
    re.IGNORECASE,
)
RANGE_RE = re.compile(
    rf"(?i)slicing\s+range:\s*\[?(?P<start>{TIMESTAMP})\]?\s*(?:to|–|—|-)\s*\[?(?P<end>{TIMESTAMP})\]?"
)
LOOSE_RE = re.compile(
    rf"^(?P<start>{TIMESTAMP})\s*(?:to|–|—|-)\s*(?P<end>{TIMESTAMP})\s*(?P<title>.*)$",
    re.IGNORECASE,
)


class ManifestError(ValueError):
    """The manifest could not be turned into clip ranges."""


@dataclass
class Clip:
    index: int
    clip_id: str
    batch: str | None
    tier: str | None
    title: str
    start: str
    end: str
    start_seconds: float
    end_seconds: float
    line: int
    stem: str = ""

    @property
    def duration(self) -> float:
        return self.end_seconds - self.start_seconds


def timestamp_to_seconds(value: str) -> float:
    parts = value.split(":")
    if len(parts) == 2:
        hours = 0.0
        minutes = float(parts[0])
        seconds = float(parts[1])
        if seconds >= 60:
            raise ValueError(f"timestamp {value!r} has {seconds} seconds")
    elif len(parts) == 3:
        hours = float(parts[0])
        minutes = float(parts[1])
        seconds = float(parts[2])
        if minutes >= 60 or seconds >= 60:
            raise ValueError(f"timestamp {value!r} is out of range")
    else:
        raise ValueError(f"could not read timestamp {value!r}")
    if hours < 0 or minutes < 0 or seconds < 0:
        raise ValueError(f"timestamp {value!r} is negative")
    return hours * 3600 + minutes * 60 + seconds


def canonical_timestamp(value: str) -> str:
    total = timestamp_to_seconds(value)
    whole = int(total)
    fraction = total - whole
    hours, remainder = divmod(whole, 3600)
    minutes, seconds = divmod(remainder, 60)
    text = f"{hours:02d}:{minutes:02d}:{seconds:02d}"
    if fraction > 1e-6:
        text += f"{fraction:.3f}"[1:].rstrip("0")
    return text


def slugify(text: str, limit: int = 80) -> str:
    text = text.replace("'", "").replace("’", "").replace("‘", "")
    text = re.sub(r"[^A-Za-z0-9]+", "-", text.lower()).strip("-")
    if len(text) > limit:
        text = text[:limit].rstrip("-")
    return text or "clip"


def parse_manifest(text: str) -> list[Clip]:
    """Turn manifest text into clips, in file order."""
    batch: str | None = None
    pending: dict | None = None
    found: list[dict] = []

    def add_range(start: str, end: str, line_no: int, title: str | None = None) -> None:
        nonlocal pending
        try:
            start_seconds = timestamp_to_seconds(start)
            end_seconds = timestamp_to_seconds(end)
            start_text = canonical_timestamp(start)
            end_text = canonical_timestamp(end)
        except ValueError as exc:
            raise ManifestError(f"line {line_no}: {exc}") from exc
        if end_seconds <= start_seconds:
            raise ManifestError(
                f"line {line_no}: range {start} to {end} does not move forward"
            )

        if pending is not None:
            item = pending
            pending = None
        else:
            item = {
                "clip_id": "",
                "batch": batch,
                "tier": None,
                "title": title or "clip",
                "line": line_no,
            }
        if title and not item.get("clip_id"):
            item["title"] = title
        item.update(
            {
                "start": start_text,
                "end": end_text,
                "start_seconds": start_seconds,
                "end_seconds": end_seconds,
            }
        )
        found.append(item)

    for line_no, raw in enumerate(text.lstrip("\ufeff").splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("<!--"):
            continue

        batch_match = BATCH_RE.match(line)
        if batch_match:
            if pending is not None:
                raise ManifestError(
                    f"Clip {pending['clip_id']} (line {pending['line']}) has no Slicing Range"
                )
            batch = batch_match.group("batch")
            continue

        heading_match = HEADING_RE.match(line)
        if heading_match:
            if pending is not None:
                raise ManifestError(
                    f"Clip {pending['clip_id']} (line {pending['line']}) has no Slicing Range"
                )
            rest = heading_match.group("rest").strip()
            tier_match = TIER_RE.match(rest)
            if tier_match:
                tier = tier_match.group("tier_name").strip()
                title = tier_match.group("title").strip()
            else:
                tier = None
                title = rest
            pending = {
                "clip_id": heading_match.group("clip_id"),
                "batch": batch,
                "tier": tier,
                "title": title.strip(" \"'"),
                "line": line_no,
            }
            continue

        range_match = RANGE_RE.search(line)
        if range_match:
            add_range(range_match.group("start"), range_match.group("end"), line_no)
            continue

        loose_match = LOOSE_RE.match(line)
        if loose_match:
            title = loose_match.group("title").strip()
            title = re.sub(r"^\([^)]*\)$", "", title).strip(" -")
            add_range(
                loose_match.group("start"),
                loose_match.group("end"),
                line_no,
                title or None,
            )

    if pending is not None:
        raise ManifestError(
            f"Clip {pending['clip_id']} (line {pending['line']}) has no Slicing Range"
        )
    if not found:
        raise ManifestError("no clip ranges found")

    width = max(2, len(str(len(found))))
    used: set[str] = set()
    clips: list[Clip] = []
    for index, item in enumerate(found, 1):
        clip = Clip(index=index, **item)
        ident = clip.clip_id or "clip"
        stem = f"{index:0{width}d}_{ident}_{slugify(clip.title)}"
        suffix = 2
        while stem in used:
            stem = f"{index:0{width}d}_{ident}_{slugify(clip.title)}-{suffix}"
            suffix += 1
        used.add(stem)
        clip.stem = stem
        clips.append(clip)
    return clips


def parse_csv(value: str | None) -> set[str]:
    if not value:
        return set()
    return {part.strip() for part in value.split(",") if part.strip()}


def select_clips(clips: list[Clip], batches: set[str], clip_ids: set[str], limit: int | None) -> list[Clip]:
    known_batches = {clip.batch for clip in clips if clip.batch}
    known_ids = {clip.clip_id for clip in clips if clip.clip_id}
    missing_batches = batches - known_batches
    missing_ids = clip_ids - known_ids
    if missing_batches:
        raise ManifestError("unknown batch(es): " + ", ".join(sorted(missing_batches)))
    if missing_ids:
        raise ManifestError("unknown clip id(s): " + ", ".join(sorted(missing_ids)))

    selected = [
        clip
        for clip in clips
        if (not batches or clip.batch in batches) and (not clip_ids or clip.clip_id in clip_ids)
    ]
    if limit is not None:
        selected = selected[:limit]
    if not selected:
        raise ManifestError("no clips matched the requested batch or clip ids")
    return selected


def resolve_yt_dlp(explicit: str | None) -> list[str]:
    if explicit:
        return [explicit]
    found = shutil.which("yt-dlp")
    if found:
        return [found]
    vendored = Path(__file__).resolve().parent / "venv" / "bin" / "yt-dlp"
    if vendored.is_file() and os.access(vendored, os.X_OK):
        return [str(vendored)]
    return [sys.executable, "-m", "yt_dlp"]


def command_version(cmd: list[str]) -> str | None:
    try:
        result = subprocess.run(
            [*cmd, "--version"],
            check=False,
            capture_output=True,
            text=True,
        )
    except OSError:
        return None
    if result.returncode != 0:
        return None
    return (result.stdout or result.stderr).strip().splitlines()[0]


def format_selector(max_height: int) -> str:
    """Prefer an editable H.264/AAC MP4, capped so a 4K master is not pulled by default."""
    if max_height > 0:
        capped = f"[height<={max_height}]"
        return (
            f"bv*[ext=mp4]{capped}+ba[ext=m4a]"
            f"/b[ext=mp4]{capped}"
            f"/bv*{capped}+ba/b{capped}"
            "/bv*+ba/b"
        )
    return "bv*[ext=mp4]+ba[ext=m4a]/b[ext=mp4]/bv*+ba/b"


def info_cache_path(outdir: Path, url: str) -> Path:
    digest = hashlib.sha256(url.encode("utf-8")).hexdigest()[:16]
    return outdir / ".cache" / f"{digest}.info.json"


def info_is_fresh(path: Path) -> bool:
    try:
        age = time.time() - path.stat().st_mtime
    except OSError:
        return False
    return age < INFO_TTL_SECONDS and path.stat().st_size > 0


def run_command(cmd: list[str]) -> int:
    print("+ " + shlex.join(cmd))
    return subprocess.run(cmd).returncode


def fetch_info(yt_dlp: list[str], url: str, info_path: Path, extra: list[str], force: bool) -> None:
    info_path.parent.mkdir(parents=True, exist_ok=True)
    if force and info_path.exists():
        info_path.unlink()
    # -o without an extension makes yt-dlp write "<stem>.info.json".
    # Path.with_suffix only strips ".json", which would miss this file.
    suffix = ".info.json"
    if not info_path.name.endswith(suffix):
        raise SystemExit(f"Internal error: info cache path must end in {suffix}")
    stem = str(info_path.parent / info_path.name[: -len(suffix)])
    cmd = [
        *yt_dlp,
        "--ignore-config",
        "--no-playlist",
        "--no-clean-info-json",
        "--skip-download",
        "--write-info-json",
        "--force-overwrites",
        *extra,
        "-o",
        stem,
        url,
    ]
    if run_command(cmd) != 0 or not info_path.is_file():
        raise SystemExit(f"Could not read video info for {url}")


def output_path(outdir: Path, clip: Clip) -> Path:
    return outdir / f"{clip.stem}.mp4"


def slice_command(
    yt_dlp: list[str],
    clip: Clip,
    outdir: Path,
    info_path: Path,
    extra: list[str],
    selector: str,
    use_preset: bool,
    precise: bool,
    force: bool,
) -> list[str]:
    cmd = [
        *yt_dlp,
        "--ignore-config",
        "--no-playlist",
        "--newline",
        "--no-clean-info-json",
        "--retries",
        "10",
        "--fragment-retries",
        "10",
        *extra,
    ]
    if use_preset:
        # Prefer H.264 + AAC and remux the merge into a plain MP4.
        cmd += ["-t", "mp4"]
    else:
        cmd += ["--merge-output-format", "mp4"]
    cmd += [
        "-f",
        selector,
        "--download-sections",
        f"*{clip.start}-{clip.end}",
    ]
    if precise:
        cmd.append("--force-keyframes-at-cuts")
    cmd.append("--force-overwrites" if force else "--no-overwrites")
    cmd += [
        "-o",
        str(outdir / f"{clip.stem}.%(ext)s"),
        "--load-info-json",
        str(info_path),
    ]
    return cmd


def probe_duration(path: Path) -> float | None:
    ffprobe = shutil.which("ffprobe")
    if ffprobe:
        result = subprocess.run(
            [
                ffprobe,
                "-v",
                "error",
                "-show_entries",
                "format=duration",
                "-of",
                "csv=p=0",
                str(path),
            ],
            check=False,
            capture_output=True,
            text=True,
        )
        if result.returncode == 0:
            try:
                return float(result.stdout.strip())
            except ValueError:
                pass

    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        return None
    # ffmpeg writes the container duration to stderr and exits non-zero when
    # it is only asked to inspect an input.
    result = subprocess.run(
        [ffmpeg, "-hide_banner", "-i", str(path)],
        check=False,
        capture_output=True,
        text=True,
    )
    match = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", result.stderr)
    if not match:
        return None
    hours, minutes, seconds = match.groups()
    return int(hours) * 3600 + int(minutes) * 60 + float(seconds)


def js_runtime_args() -> list[str]:
    """Allow YouTube's challenge solver, and enable Node when it is new enough.

    yt-dlp turns Deno on by default and ignores Node older than 22. The solver
    script stays off until --remote-components ejs:github is set.
    """
    args = ["--remote-components", "ejs:github"]
    if shutil.which("deno"):
        return args
    node = shutil.which("node")
    if node:
        result = subprocess.run([node, "--version"], check=False, capture_output=True, text=True)
        numbers = [int(part) for part in re.findall(r"\d+", result.stdout)[:3]]
        if tuple(numbers) >= (22, 0, 0):
            return [*args, "--js-runtimes", "node"]
    for runtime in ("quickjs", "bun"):
        if shutil.which(runtime):
            return [*args, "--js-runtimes", runtime]
    return args


def finished_file(path: Path) -> bool:
    return path.is_file() and path.stat().st_size > 0


def slice_one(
    yt_dlp: list[str],
    clip: Clip,
    outdir: Path,
    info_path: Path,
    extra: list[str],
    selector: str,
    use_preset: bool,
    precise: bool,
    force: bool,
) -> bool:
    destination = output_path(outdir, clip)
    if finished_file(destination) and not force:
        print(f"  already exists, skipping {destination}")
        return True

    cmd = slice_command(
        yt_dlp, clip, outdir, info_path, extra, selector, use_preset, precise, force
    )
    if run_command(cmd) != 0 or not finished_file(destination):
        print(f"  failed: {destination.name}")
        return False

    actual = probe_duration(destination)
    expected = clip.duration
    if actual is None:
        return True
    delta = actual - expected
    print(f"  duration {actual:.1f}s (manifest {expected:.0f}s, {delta:+.1f}s)")
    # Keyframe cuts can run long. A whole-video download is a different failure.
    if actual < 1 or delta > 20:
        print("  file length does not match the requested range")
        return False
    if precise and abs(delta) > 2:
        print("  precise cut is more than 2s off the manifest range")
    return True


def describe(clips: list[Clip], outdir: Path) -> None:
    print(f"Loaded {len(clips)} clip(s).")
    for clip in clips:
        batch = f"batch {clip.batch}  " if clip.batch else ""
        ident = clip.clip_id or "—"
        print(
            f"  {clip.stem}.mp4"
            f"  {ident:<6} {batch}{clip.start} -> {clip.end}"
            f"  ({clip.duration:.0f}s)  {clip.title}"
        )
    print(f"Output directory: {outdir}")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Stream-slice manifest ranges from a video URL with yt-dlp.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
examples:
  %(prog)s "https://www.youtube.com/watch?v=VIDEO"
  %(prog)s URL --dry-run
  %(prog)s URL --batch 1
  %(prog)s URL --clips 1.1,1.2
  %(prog)s URL --fast

By default each cut is re-encoded so the file starts and ends on the manifest
timestamps (--force-keyframes-at-cuts). --fast stream-copies instead, which is
much quicker and snaps each cut to the nearest keyframe.
        """.rstrip(),
    )
    parser.add_argument("url", help="Video URL, for example a YouTube watch link")
    parser.add_argument(
        "-m",
        "--manifest",
        default="top_5_manifest.txt",
        help="Manifest path (default: top_5_manifest.txt)",
    )
    parser.add_argument(
        "-o",
        "--outdir",
        default="./clips/raw",
        help="Directory for the MP4 slices (default: ./clips/raw)",
    )
    parser.add_argument(
        "--batch",
        help="Comma-separated batch numbers to slice, for example 1,2",
    )
    parser.add_argument(
        "--clips",
        help="Comma-separated clip ids to slice, for example 1.1,5.7",
    )
    parser.add_argument(
        "--limit",
        type=int,
        help="Slice only the first N selected clips",
    )
    parser.add_argument(
        "--max-height",
        type=int,
        default=1080,
        help="Highest video height to download (default: 1080, 0 for no cap)",
    )
    parser.add_argument(
        "-f",
        "--format",
        help="yt-dlp format selector. Replaces the built-in MP4 selector",
    )
    parser.add_argument(
        "--fast",
        action="store_true",
        help="Stream-copy the section instead of re-encoding the cut",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Re-download slices even when the MP4 is already in the output directory",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Parse the manifest and print the slices without downloading",
    )
    parser.add_argument("--cookies", help="Cookie file to pass through to yt-dlp")
    parser.add_argument(
        "--cookies-from-browser",
        help="Browser to read cookies from, passed through to yt-dlp",
    )
    parser.add_argument("--yt-dlp", help="Path to the yt-dlp executable")
    return parser


def extra_yt_dlp_args(args: argparse.Namespace) -> list[str]:
    extra: list[str] = []
    if args.cookies:
        extra += ["--cookies", args.cookies]
    if args.cookies_from_browser:
        extra += ["--cookies-from-browser", args.cookies_from_browser]
    return extra


def main(argv: list[str] | None = None) -> int:
    try:
        sys.stdout.reconfigure(line_buffering=True)
        sys.stderr.reconfigure(line_buffering=True)
    except (AttributeError, OSError):
        pass

    args = build_parser().parse_args(argv)
    if args.limit is not None and args.limit < 1:
        print("--limit must be at least 1", file=sys.stderr)
        return 1
    if args.max_height < 0:
        print("--max-height must be 0 or greater", file=sys.stderr)
        return 1

    manifest = Path(args.manifest)
    if not manifest.is_file():
        print(f"Manifest not found: {manifest}", file=sys.stderr)
        return 1
    try:
        clips = parse_manifest(manifest.read_text(encoding="utf-8"))
        selected = select_clips(clips, parse_csv(args.batch), parse_csv(args.clips), args.limit)
    except ManifestError as exc:
        print(f"Manifest error: {exc}", file=sys.stderr)
        return 1
    except OSError as exc:
        print(f"Could not read {manifest}: {exc}", file=sys.stderr)
        return 1

    outdir = Path(args.outdir)
    describe(selected, outdir)
    if args.dry_run:
        return 0

    yt_dlp = resolve_yt_dlp(args.yt_dlp)
    version = command_version(yt_dlp)
    if version is None:
        print(
            "yt-dlp is not runnable. Install it, activate the project venv, or pass --yt-dlp.",
            file=sys.stderr,
        )
        return 1
    if shutil.which("ffmpeg") is None:
        print("ffmpeg is required for --download-sections and was not found on PATH.", file=sys.stderr)
        return 1
    print(f"Using yt-dlp {version} ({shlex.join(yt_dlp)})")

    outdir.mkdir(parents=True, exist_ok=True)
    info_path = info_cache_path(outdir, args.url)
    extra = extra_yt_dlp_args(args) + js_runtime_args()
    selector = args.format or format_selector(args.max_height)
    use_preset = args.format is None
    precise = not args.fast

    if not info_is_fresh(info_path):
        fetch_info(yt_dlp, args.url, info_path, extra, force=True)

    failures: list[Clip] = []
    refreshed_after_failure = False
    for position, clip in enumerate(selected, 1):
        print(
            f"\n[{position}/{len(selected)}] {clip.clip_id or clip.stem}"
            f"  {clip.title}  ({clip.start} -> {clip.end})"
        )
        if not info_is_fresh(info_path):
            fetch_info(yt_dlp, args.url, info_path, extra, force=True)
        ok = slice_one(
            yt_dlp, clip, outdir, info_path, extra, selector, use_preset, precise, args.force
        )
        if ok:
            continue
        if not refreshed_after_failure:
            refreshed_after_failure = True
            print("  refreshing video info and retrying this clip")
            fetch_info(yt_dlp, args.url, info_path, extra, force=True)
            ok = slice_one(
                yt_dlp,
                clip,
                outdir,
                info_path,
                extra,
                selector,
                use_preset,
                precise,
                True,
            )
        if not ok:
            failures.append(clip)

    print()
    if failures:
        print(f"{len(failures)} clip(s) failed:")
        for clip in failures:
            print(f"  {clip.clip_id or clip.stem}  {clip.title}")
        print(f"Successful slices are in {outdir}/")
        return 1

    print(f"Saved {len(selected)} slice(s) in {outdir}/")
    return 0


if __name__ == "__main__":
    sys.exit(main())
