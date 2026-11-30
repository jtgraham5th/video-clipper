"""Command line: one YouTube URL in, raw clips out."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from urllib.parse import urlparse

from pipeline.opus import OpusError, clean_api_key, finish_clips
from pipeline.run import (
    ROOT,
    CaptionError,
    CheckError,
    CursorAgentError,
    RunFailed,
    SliceError,
    cut_clips,
    produce,
    report_startup,
)

DEFAULT_MODEL = "composer-2.5"
_KEY_URL = "https://cursor.com/dashboard/integrations"
STEPS = ("archive", "captions", "transcript", "archivist", "editors", "ranker", "broll", "slice")
STARTS = (*STEPS, "opus")


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        description=(
            "Download captions for a YouTube video, pick clip ranges with local "
            "Cursor agents, and cut the top 5 into clips/raw."
        ),
        epilog=(
            "Set CURSOR_API_KEY to a user API key from "
            f"{_KEY_URL}. Set OPUSCLIP_API_KEY in the same shell before --from opus. "
            "Agents run on this machine in the video-clipper directory.\n\n"
            "examples:\n"
            "  orchestrate URL --from editors\n"
            "  orchestrate URL --from editors --batch 2\n"
            "  orchestrate URL --from ranker --keep-clips\n"
            "  orchestrate URL --through ranker\n"
            "  orchestrate URL --from broll\n"
            "  orchestrate URL --from slice\n"
            "  orchestrate URL --from opus"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("url", help="YouTube URL for the long-form video.")
    parser.add_argument("--model", default=DEFAULT_MODEL, help=f"Model id. Default: {DEFAULT_MODEL}.")
    parser.add_argument(
        "--from",
        dest="start",
        choices=STARTS,
        default="archive",
        help=(
            "First step to run. Later steps still run, except broll and opus, which run "
            "alone. opus captions the MP4s already in clips/raw. A full run still stops "
            "at slice. Default: archive, which files the current top_5_manifest.txt "
            "before a new show is clipped."
        ),
    )
    parser.add_argument(
        "--through",
        choices=("ranker",),
        help="Stop after this step. --through ranker skips B-roll and the cut.",
    )
    parser.add_argument(
        "--batch",
        type=int,
        help="With --from editors, rerun only this batch, then rank and slice.",
    )
    parser.add_argument(
        "--no-slice",
        action="store_true",
        help="Stop after top_5_manifest.txt instead of cutting MP4s.",
    )
    parser.add_argument(
        "--keep-clips",
        action="store_true",
        help="With --from ranker, rewrite descriptions and comment questions on the current top 5.",
    )
    parser.add_argument(
        "--clips",
        help="With --from opus or --from slice, comma-separated clip ids (e.g. 1.1,2.5).",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print the phase list and exit without downloading or calling Cursor.",
    )
    args = parser.parse_args(argv)
    _require_url(args.url)
    args.start = _resolve_start(args.start, args.batch, args.keep_clips, args.through)
    if args.clips and args.start not in {"opus", "slice"}:
        raise SystemExit("--clips is only valid with --from opus or --from slice.")

    if args.dry_run:
        json.dump(
            {
                "url": args.url,
                "model": args.model,
                "dry_run": True,
                "start": args.start,
                "batch": args.batch,
                "through": args.through,
                "phases": _phases(args.start, keep_clips=args.keep_clips, through=args.through),
            },
            sys.stdout,
            indent=2,
        )
        sys.stdout.write("\n")
        raise SystemExit(0)

    if args.start == "opus":
        _run_opus(args.url, args.model, clip_ids=_parse_clip_ids(args.clips))
        return

    api_key = _api_key()
    if args.start != "slice" and not api_key:
        print(f"Set CURSOR_API_KEY to a user API key from {_KEY_URL}", file=sys.stderr)
        raise SystemExit(1)

    phases: list[dict[str, object]] = []
    code = 0
    try:
        phases = asyncio.run(
            produce(
                args.url,
                root=ROOT,
                model=args.model,
                api_key=api_key,
                start=args.start,
                batch=args.batch,
                keep_current=args.keep_clips,
                through=args.through,
            )
        )
        skip_cut = (
            args.no_slice
            or args.start == "broll"
            or args.keep_clips
            or args.through == "ranker"
        )
        if not skip_cut:
            only = _parse_clip_ids(args.clips) if args.start == "slice" else None
            cut_clips(args.url, ROOT, clip_ids=only)
    except KeyboardInterrupt:
        code = 130
    except (CaptionError, SliceError) as exc:
        print(str(exc), file=sys.stderr)
        code = 1
    except CursorAgentError as exc:
        report_startup(exc)
        code = 1
    except (RunFailed, CheckError) as exc:
        print(str(exc), file=sys.stderr)
        code = 2
    json.dump({"url": args.url, "model": args.model, "phases": phases}, sys.stdout, indent=2)
    sys.stdout.write("\n")
    raise SystemExit(code)


def _run_opus(url: str, model: str, *, clip_ids: list[str] | None = None) -> None:
    api_key = _secret("OPUSCLIP_API_KEY")
    if not api_key:
        print("Set OPUSCLIP_API_KEY in the shell that runs orchestrate.", file=sys.stderr)
        raise SystemExit(1)
    phases: list[dict[str, object]] = []
    code = 0
    try:
        phases = finish_clips(ROOT, api_key=api_key, clip_ids=clip_ids)
    except KeyboardInterrupt:
        code = 130
    except OpusError as exc:
        print(str(exc), file=sys.stderr)
        code = 1
    json.dump({"url": url, "model": model, "phases": phases}, sys.stdout, indent=2)
    sys.stdout.write("\n")
    raise SystemExit(code)


def _parse_clip_ids(value: str | None) -> list[str] | None:
    if value is None:
        return None
    ids = [part.strip() for part in value.split(",") if part.strip()]
    if not ids:
        raise SystemExit("--clips needs at least one clip id.")
    if len(ids) != len(set(ids)):
        raise SystemExit("--clips has duplicate clip ids.")
    return ids


def _phases(start: str, *, keep_clips: bool = False, through: str | None = None) -> list[str]:
    if keep_clips:
        return ["ranker"]
    if start == "opus":
        return ["opus"]
    if start == "broll":
        return ["broll"]
    phases = list(STEPS[STEPS.index(start) :])
    if through == "ranker":
        return phases[: phases.index("ranker") + 1]
    return phases


def _api_key() -> str:
    return _secret("CURSOR_API_KEY")


def _secret(name: str) -> str:
    raw = os.environ.get(name, "")
    key = clean_api_key(raw)
    if raw.strip() != key and key:
        print(
            f"{name} contained whitespace or quotes. Using the cleaned key.",
            file=sys.stderr,
        )
    return key


def _resolve_start(
    start: str,
    batch: int | None,
    keep_clips: bool = False,
    through: str | None = None,
) -> str:
    if keep_clips and start != "ranker":
        raise SystemExit("--keep-clips is only valid with --from ranker.")
    if keep_clips and through:
        raise SystemExit("--keep-clips already stops at the ranker.")
    if through == "ranker" and start in {"broll", "slice", "opus"}:
        raise SystemExit("--through ranker needs a start that reaches the ranker.")
    if batch is not None and batch < 1:
        raise SystemExit("--batch must be 1 or greater.")
    if batch is not None and start not in {"archive", "captions", "editors"}:
        raise SystemExit("--batch is only valid with --from editors.")
    if batch is not None:
        return "editors"
    return start


def _require_url(url: str) -> None:
    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise SystemExit("The video must be an http(s) URL.")


if __name__ == "__main__":
    main()
