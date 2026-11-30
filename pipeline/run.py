"""Run the local agents and the caption and slice scripts."""

from __future__ import annotations

import asyncio
import subprocess
import sys
from pathlib import Path
from typing import Any, Callable

from cursor_sdk import (
    AgentOptions,
    AsyncClient,
    CursorAgentError,
    IntegrationNotConnectedError,
    LocalAgentOptions,
)

from pipeline.archive import archive_manifest, remember_source
from pipeline.checks import (
    CheckError,
    check_batch_file,
    check_top_five,
    check_top_five_publish_copy,
    load_batches,
    merge_candidate_files,
)
from pipeline.prompts import archivist_prompt, editor_prompt, ranker_prompt, repair_prompt, shot_list_prompt
from pipeline.shotlist import check_shot_list, deep_dive_clips
from pipeline.transcript import (
    CaptionError,
    download_captions,
    excerpt,
    find_captions,
    read_transcript,
    write_transcript,
)

ROOT = Path(__file__).resolve().parents[1]


class RunFailed(Exception):
    """A local agent run finished with a non-success status."""


async def produce(
    url: str,
    *,
    root: Path,
    model: str,
    api_key: str,
    start: str = "captions",
    batch: int | None = None,
    keep_current: bool = False,
    through: str | None = None,
) -> list[dict[str, Any]]:
    if start == "slice":
        return []

    phases: list[dict[str, Any]] = []
    fresh_captions = False
    if start == "archive":
        archived = archive_manifest(root)
        phases.append(
            {
                "role": "archive",
                "status": "finished",
                "archived": str(archived) if archived else None,
            }
        )
        start = "captions"
    if start == "captions":
        from slice_manifest import js_runtime_args, resolve_yt_dlp

        captions = download_captions(url, root, resolve_yt_dlp(None), js_runtime_args())
        print(f"wrote {write_transcript(captions, root)}", file=sys.stderr)
        fresh_captions = True
        start = "archivist"
    elif start == "transcript":
        print(f"wrote {write_transcript(find_captions(root), root)}", file=sys.stderr)
        start = "archivist"

    rows = read_transcript(root / "transcript.txt")
    async with await AsyncClient.launch_bridge(workspace=str(root)) as client:
        if start == "broll":
            await _shot_lists(client, phases, rows, root=root, model=model, api_key=api_key)
            return phases
        if start == "archivist":
            await _run_agent(
                client,
                phases,
                name="archivist",
                prompt=archivist_prompt(),
                root=root,
                model=model,
                api_key=api_key,
                accept=lambda: _accept(load_batches, root / "batches.json", rows),
            )
            start = "editors"
        if start == "ranker" and keep_current:
            manifest = root / "top_5_manifest.txt"
            skeleton = _clip_skeleton(manifest)
            await _run_agent(
                client,
                phases,
                name="ranker",
                prompt=ranker_prompt(keep_current=True),
                root=root,
                model=model,
                api_key=api_key,
                accept=lambda: _accept(_accept_republish, manifest, skeleton),
            )
            if fresh_captions:
                remember_source(root)
            return phases
        batches = load_batches(root / "batches.json", rows)
        if start == "editors":
            await _edit_batches(
                client,
                phases,
                batches,
                rows,
                root=root,
                model=model,
                api_key=api_key,
                only=batch,
            )
            start = "ranker"
        if start == "ranker":
            merge_candidate_files(_candidate_paths(root, batches), root / "candidates_manifest.txt")
            print(f"wrote {root / 'candidates_manifest.txt'}", file=sys.stderr)
            await _run_agent(
                client,
                phases,
                name="ranker",
                prompt=ranker_prompt(),
                root=root,
                model=model,
                api_key=api_key,
                accept=lambda: _accept(check_top_five, root / "top_5_manifest.txt"),
            )
            if fresh_captions:
                remember_source(root)
            if through == "ranker":
                return phases
            start = "broll"
        if start == "broll":
            await _shot_lists(client, phases, rows, root=root, model=model, api_key=api_key)

    return phases


async def _edit_batches(
    client: AsyncClient,
    phases: list[dict[str, Any]],
    batches: list[dict[str, object]],
    rows: list[tuple[int, str]],
    *,
    root: Path,
    model: str,
    api_key: str,
    only: int | None = None,
) -> None:
    folder = root / "candidates"
    folder.mkdir(parents=True, exist_ok=True)
    selected = [item for item in batches if only is None or int(item["batch"]) == only]
    if not selected:
        raise CheckError(f"batches.json has no batch {only}.")

    async def edit(batch: dict[str, object]) -> None:
        number = int(batch["batch"])
        window = excerpt(rows, str(batch["start"]), str(batch["end"]), last=number == len(batches))
        if not window.strip():
            raise CheckError(f"Batch {number} does not cover any transcript lines.")
        path = folder / f"batch-{number}.txt"
        await _run_agent(
            client,
            phases,
            name=f"editor-{number}",
            prompt=editor_prompt(batch, window),
            root=root,
            model=model,
            api_key=api_key,
            accept=lambda: _accept(check_batch_file, path, number),
        )

    results = await asyncio.gather(*(edit(batch) for batch in selected), return_exceptions=True)
    startup: CursorAgentError | None = None
    failed: Exception | None = None
    for result in results:
        if isinstance(result, CursorAgentError):
            startup = startup or result
        elif isinstance(result, Exception):
            failed = failed or result
    if startup is not None:
        raise startup
    if failed is not None:
        raise failed


async def _shot_lists(
    client: AsyncClient,
    phases: list[dict[str, Any]],
    rows: list[tuple[int, str]],
    *,
    root: Path,
    model: str,
    api_key: str,
) -> None:
    folder = root / "broll"
    folder.mkdir(parents=True, exist_ok=True)
    try:
        clips = deep_dive_clips(root / "top_5_manifest.txt")
    except CheckError as exc:
        if "no Tier 2" in str(exc):
            print("no deep-dive clips; skipping shot lists", file=sys.stderr)
            return
        raise

    async def write_one(clip: Any) -> None:
        window = excerpt(rows, clip.start, clip.end, last=True)
        if not window.strip():
            raise CheckError(f"Clip {clip.clip_id} does not cover any transcript lines.")
        path = folder / f"{clip.clip_id}.txt"
        if path.is_file() and _problem(lambda: check_shot_list(path, clip, window)) is None:
            print(f"keeping existing broll/{clip.clip_id}.txt", file=sys.stderr)
            return
        await _run_agent(
            client,
            phases,
            name=f"shot-list-{clip.clip_id}",
            prompt=shot_list_prompt(clip.clip_id, clip.title, clip.start, clip.end, window),
            root=root,
            model=model,
            api_key=api_key,
            accept=lambda: _accept(check_shot_list, path, clip, window),
        )

    results = await asyncio.gather(*(write_one(clip) for clip in clips), return_exceptions=True)
    startup: CursorAgentError | None = None
    failed: Exception | None = None
    for result in results:
        if isinstance(result, CursorAgentError):
            startup = startup or result
        elif isinstance(result, Exception):
            failed = failed or result
    if startup is not None:
        raise startup
    if failed is not None:
        raise failed


async def _run_agent(
    client: AsyncClient,
    phases: list[dict[str, Any]],
    *,
    name: str,
    prompt: str,
    root: Path,
    model: str,
    api_key: str,
    accept: Callable[[], None],
) -> None:
    async with await client.agents.create(
        AgentOptions(
            name=name,
            model=model,
            api_key=api_key,
            local=LocalAgentOptions(cwd=root),
        )
    ) as agent:
        phase = await _send(agent, name, prompt)
        phases.append(phase)
        _raise_if_unfinished(phase)
        problem = _problem(accept)
        if problem is None:
            return
        print(f"{name} needs a fix: {problem}", file=sys.stderr)
        phase = await _send(agent, name, repair_prompt(problem))
        phases.append(phase)
        _raise_if_unfinished(phase)
        problem = _problem(accept)
        if problem is not None:
            raise CheckError(f"{name}: {problem}")


async def _send(agent: Any, name: str, prompt: str) -> dict[str, Any]:
    run = await agent.send(prompt)
    print(f"{name} agent_id={agent.agent_id} run_id={run.id}", file=sys.stderr)
    result = await run.wait()
    text = result.result or ""
    preview = " ".join(text.split())[:200]
    print(f"{name} status={result.status} preview={preview}", file=sys.stderr)
    return {
        "role": name,
        "agent_id": result.agent_id,
        "run_id": result.id,
        "status": result.status,
        "result": text[:2000],
        "duration_ms": result.duration_ms,
    }


def _candidate_paths(root: Path, batches: list[dict[str, object]]) -> list[Path]:
    paths = [root / "candidates" / f"batch-{batch['batch']}.txt" for batch in batches]
    missing = [path.name for path in paths if not path.is_file()]
    if missing:
        raise CheckError(
            "Missing candidate files: " + ", ".join(missing) + ". Rerun those batches with --from editors."
        )
    return paths


def cut_clips(url: str, root: Path, *, clip_ids: list[str] | None = None) -> None:
    outdir = root / "clips" / "raw"
    outdir.mkdir(parents=True, exist_ok=True)
    command = [sys.executable, str(root / "slice_manifest.py"), url]
    if clip_ids is None:
        for old in outdir.glob("*.mp4"):
            old.unlink()
    else:
        wanted = list(dict.fromkeys(clip_ids))
        if not wanted:
            return
        for clip_id in wanted:
            for old in outdir.glob(f"*_{clip_id}_*.mp4"):
                old.unlink()
        command.extend(["--clips", ",".join(wanted)])
    completed = subprocess.run(command, cwd=root, check=False)
    if completed.returncode != 0:
        raise SliceError(f"slice_manifest.py exited {completed.returncode}.")


def _clip_skeleton(path: Path) -> str:
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError as exc:
        raise CheckError(f"{path.name} was not written.") from exc
    kept = [
        line.rstrip()
        for line in text.splitlines()
        if not line.lstrip().startswith("- Description:")
        and not line.lstrip().startswith("- Comment Question:")
    ]
    return "\n".join(kept).strip()


def _accept_republish(path: Path, skeleton: str) -> None:
    # Manual desk confirm may keep a non-3/2 tier mix. Only lock the five clips
    # and require Description / Comment Question.
    check_top_five_publish_copy(path)
    if _clip_skeleton(path) != skeleton:
        raise CheckError(
            "The clip headings, ranges, hooks, payoffs, or overlays changed. "
            "Put those lines back and change only Description and Comment Question."
        )


def _accept(func: Callable[..., None], *args: object) -> None:
    func(*args)


def _problem(accept: Callable[[], None]) -> str | None:
    try:
        accept()
    except CheckError as exc:
        return str(exc)
    return None


def _raise_if_unfinished(phase: dict[str, Any]) -> None:
    if phase["status"] != "finished":
        raise RunFailed(f"{phase['role']} run {phase['status']}: {phase['run_id']}")


def report_startup(err: CursorAgentError) -> None:
    extra = f", code={err.code}" if err.code else ""
    print(
        f"startup failed: {err.message}{extra}, retryable={err.is_retryable}, request_id={err.request_id}",
        file=sys.stderr,
    )
    if isinstance(err, IntegrationNotConnectedError):
        print(err.help_url, file=sys.stderr)


class SliceError(Exception):
    """slice_manifest.py did not finish the cuts."""


__all__ = [
    "CaptionError",
    "CheckError",
    "CursorAgentError",
    "ROOT",
    "RunFailed",
    "SliceError",
    "cut_clips",
    "produce",
    "report_startup",
]
