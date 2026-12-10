"""Localhost desk for reviewing, downloading, and posting clips."""

from __future__ import annotations

import json
import mimetypes
import os
import queue
import re
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlparse

from pipeline.archive import load_source, reset_working_project
from pipeline.opus import clean_api_key, read_usage, usage_delta
from pipeline.progress import parse_progress_line
from pipeline.custom_clip import (
    build_custom_block,
    next_custom_clip_id,
    replace_block,
    source_duration_seconds,
    upsert_custom,
    write_candidates,
)
from pipeline.review import (
    ClipBlock,
    group_by_batch,
    missing_publish_copy,
    read_blocks,
    select_top,
    swap_blocks,
    tier_warning,
    write_top_five,
)
from pipeline.run import ROOT
from pipeline.youtube_post import (
    THUMBNAIL_AT_SECONDS,
    YouTubePostError,
    archive_posted_video,
    auth_status,
    extract_thumbnail,
    get_credentials,
    list_post_videos_from_manifest,
    load_post_dir,
    pick_directory,
    post_comment,
    resolve_media_path,
    resolve_thumbnail_file,
    save_post_dir,
    upload_video,
)

HOST = "127.0.0.1"
PORT = 8765
TRACKER = (
    "archive",
    "captions",
    "transcript",
    "archivist",
    "editors",
    "ranker",
    "review",
    "broll",
    "slice",
    "opus",
)
_SAFE_NAME = re.compile(r"^[A-Za-z0-9._-]+$")


class Desk:
    def __init__(self, root: Path = ROOT) -> None:
        self.root = root
        self.lock = threading.Lock()
        self.events: queue.Queue[dict[str, Any]] = queue.Queue()
        self.url = ""
        self.step = "idle"
        self.tracker = "archive"
        self.error = ""
        self.log: list[str] = []
        self.busy = False
        self.top: list[ClipBlock] = []
        self.candidates: list[ClipBlock] = []
        self.downloads: list[dict[str, Any]] = []
        self.finished: list[dict[str, Any]] = []
        self.opus_summary: dict[str, Any] | None = None
        self._current_download: int | None = None
        self._process: subprocess.Popen[str] | None = None
        self._load_existing_manifests()

    def snapshot(self) -> dict[str, Any]:
        with self.lock:
            show = self._show()
            warning = None
            if self.step == "review":
                kept = sum(1 for item in self.downloads if item.get("ready") and item.get("file"))
                if len(self.top) != 5:
                    needed = 5 - len(self.top)
                    warning = (
                        f"Top 5 has {len(self.top)} clip(s). "
                        f"Add {needed} more from candidates before confirming."
                    )
                    if kept:
                        warning += f" {kept} downloaded clip(s) will be kept."
                else:
                    warning = tier_warning(self.top)
                missing = missing_publish_copy(self.top)
                if missing:
                    note = (
                        "Confirm will generate Description and Comment Question for: "
                        + ", ".join(missing)
                    )
                    warning = f"{warning} {note}".strip() if warning else note
            chosen = {block.clip_id for block in self.top}
            available = [block for block in self.candidates if block.clip_id not in chosen]
            pool = list(self.candidates) + list(self.top)
            return {
                "url": self.url or show.get("url", ""),
                "show": show,
                "step": self.step,
                "workflow": self._workflow(),
                "busy": self.busy,
                "error": self.error,
                "warning": warning,
                "candidates": group_by_batch(available),
                "top5": [block.as_dict() for block in self.top],
                "downloads": self._downloads_snapshot(),
                "finished": list(self.finished),
                "opus_summary": dict(self.opus_summary) if self.opus_summary else None,
                "archives": self._list_dir(self.root / "archive", ".txt"),
                "broll": self._list_dir(self.root / "broll", ".txt"),
                "transcript": (self.root / "transcript.txt").is_file(),
                "source_duration": source_duration_seconds(self.root, pool),
                "log": self.log[-80:],
            }

    def _workflow(self) -> list[dict[str, str]]:
        order = ["start", "review", "confirm", "download"]
        current = {
            "idle": "start",
            "running": "start",
            "review": "review",
            "confirming": "confirm",
            "downloading": "download",
            "ready_for_opus": "download",
            "opus": "download",
            "done": "download",
            "error": "start",
        }.get(self.step, "start")
        idx = order.index(current)
        labels = {
            "start": "Start",
            "review": "Review",
            "confirm": "Confirm",
            "download": "Download",
        }
        steps: list[dict[str, str]] = []
        for position, key in enumerate(order):
            status = "done" if position < idx else "current" if position == idx else "todo"
            if self.step == "done" and key == "download":
                status = "done"
            steps.append(
                {
                    "id": key,
                    "label": f"{position + 1}. {labels[key]}",
                    "status": status,
                    "clickable": status == "done" and not self.busy,
                }
            )
        return steps

    def _load_existing_manifests(self) -> None:
        """Use candidates_manifest.txt and top_5_manifest.txt already in the project root."""
        candidates = read_blocks(self.root / "candidates_manifest.txt")
        top = read_blocks(self.root / "top_5_manifest.txt")
        self.candidates = candidates
        self.top = top
        show = self._show()
        if not self.url:
            self.url = show.get("url", "")
        if not top:
            return
        self.downloads = [
            {
                "clip_id": block.clip_id,
                "title": block.title,
                "percent": 0.0,
                "file": "",
                "ready": False,
            }
            for block in top
        ]
        self._mark_downloads_ready()
        if self.downloads and all(item.get("ready") and item.get("file") for item in self.downloads):
            self._mark_finished_ready()
            self.step = "done"
            self.tracker = "slice"
            return
        self.step = "review"
        self.tracker = "review"

    def start(self, url: str) -> None:
        cleaned = url.strip()
        if not cleaned.startswith("http"):
            raise ValueError("Enter an http(s) YouTube URL.")
        if not os.environ.get("CURSOR_API_KEY", "").strip():
            raise RuntimeError(
                "Set CURSOR_API_KEY in the shell that launched the desk, then restart the desk."
            )
        with self.lock:
            if self.busy:
                raise RuntimeError("A job is already running.")
            self.url = cleaned
            self.busy = True
            self.error = ""
            self.step = "running"
            self.tracker = "archive"
            self.top = []
            self.candidates = []
            self.downloads = []
            self.finished = []
            self.opus_summary = None
            self.log = []
        self._emit({"type": "state", "state": self.snapshot()})
        threading.Thread(target=self._run_start, daemon=True).start()

    def new_project(self) -> None:
        with self.lock:
            if self.busy:
                raise RuntimeError("A job is already running. Wait for it to finish, then start a new project.")
            result = reset_working_project(self.root)
            self.url = ""
            self.step = "idle"
            self.tracker = "archive"
            self.error = ""
            self.top = []
            self.candidates = []
            self.downloads = []
            self.finished = []
            self.opus_summary = None
            self.log = []
            self._current_download = None
            archived = result.get("archived")
            note = str(result.get("archive_note") or "")
            removed = result.get("removed") or []
            if archived:
                self.log.append(f"Archived previous top 5 to {archived}.")
            elif note:
                self.log.append(f"Could not archive previous top 5: {note}")
            count = len(removed) if isinstance(removed, list) else 0
            self.log.append(f"Cleared {count} working project path(s) for a new project.")
        self._emit({"type": "state", "state": self.snapshot()})

    def swap(self, top_id: str, candidate_id: str) -> None:
        with self.lock:
            if self.step != "review":
                raise RuntimeError("Swap is only available during review.")
            self.top = swap_blocks(
                self.top,
                self.candidates,
                top_id=top_id,
                candidate_id=candidate_id,
            )
        self._emit({"type": "state", "state": self.snapshot()})

    def set_top(self, clip_ids: list[str]) -> None:
        with self.lock:
            if self.step != "review":
                raise RuntimeError("Editing the top 5 is only available during review.")
            pool = list(self.candidates) + list(self.top)
            self.top = select_top(pool, clip_ids)
        self._emit({"type": "state", "state": self.snapshot()})

    def clear_top(self) -> None:
        with self.lock:
            if self.step != "review":
                raise RuntimeError("Clear is only available during review.")
            self.top = []
        self._emit({"type": "state", "state": self.snapshot()})

    def save_custom_clip(self, start: str, end: str, clip_id: str | None = None) -> None:
        """Create a custom candidate or edit an existing clip's range and copy."""
        with self.lock:
            if self.step != "review":
                raise RuntimeError("Custom clips are only available during review.")
            if self.busy:
                raise RuntimeError("A job is already running.")
            pool = list(self.candidates) + list(self.top)
            duration = source_duration_seconds(self.root, pool)
            cleaned_id = (clip_id or "").strip()
            if cleaned_id:
                existing = next((block for block in pool if block.clip_id == cleaned_id), None)
                if existing is None:
                    raise ValueError(f"Unknown clip id: {cleaned_id}")
                updated = build_custom_block(
                    self.root,
                    start=start,
                    end=end,
                    clip_id=cleaned_id,
                    source_duration=duration or None,
                    existing=existing,
                )
                if any(block.clip_id == cleaned_id for block in self.candidates):
                    self.candidates = replace_block(self.candidates, updated)
                else:
                    self.candidates = upsert_custom(self.candidates, updated)
                if any(block.clip_id == cleaned_id for block in self.top):
                    self.top = replace_block(self.top, updated)
                    write_top_five(self.root / "top_5_manifest.txt", self.top)
            else:
                new_id = next_custom_clip_id(pool)
                updated = build_custom_block(
                    self.root,
                    start=start,
                    end=end,
                    clip_id=new_id,
                    source_duration=duration or None,
                )
                self.candidates = upsert_custom(self.candidates, updated)
            write_candidates(self.root / "candidates_manifest.txt", self.candidates)
            self.log.append(
                f"{'Updated' if cleaned_id else 'Created'} clip {updated.clip_id}: "
                f"{updated.start} → {updated.end}."
            )
        self._emit({"type": "state", "state": self.snapshot()})

    def confirm(self) -> None:
        with self.lock:
            if self.step != "review":
                raise RuntimeError("Confirm is only available during review.")
            if self.busy:
                raise RuntimeError("A job is already running.")
            if len(self.top) != 5:
                raise ValueError("Confirm needs five top clips.")
            if not os.environ.get("CURSOR_API_KEY", "").strip():
                raise RuntimeError(
                    "Set CURSOR_API_KEY in the shell that launched the desk, then restart the desk."
                )
            write_top_five(self.root / "top_5_manifest.txt", self.top)
            need_copy = missing_publish_copy(self.top)
            top_ids = {block.clip_id for block in self.top}
            for item in self.downloads:
                clip_id = str(item.get("clip_id") or "")
                if clip_id and clip_id not in top_ids:
                    _delete_clip_files(self.root, clip_id, str(item.get("file") or ""))
            # Rehydrate from disk so a desk restart does not re-slice existing MP4s.
            self.downloads = [
                {
                    "clip_id": block.clip_id,
                    "title": block.title,
                    "percent": 0.0,
                    "file": "",
                    "ready": False,
                }
                for block in self.top
            ]
            self._mark_downloads_ready()
            ready_by_id = {
                str(item["clip_id"]): item
                for item in self.downloads
                if item.get("clip_id") and item.get("ready") and item.get("file")
            }
            slice_ids = [
                block.clip_id for block in self.top if block.clip_id not in ready_by_id
            ]
            self.busy = True
            self.error = ""
            self.step = "confirming"
            self.tracker = "broll"
            self.opus_summary = None
            self.downloads = [
                dict(ready_by_id[block.clip_id])
                if block.clip_id in ready_by_id
                else {
                    "clip_id": block.clip_id,
                    "title": block.title,
                    "percent": 0.0,
                    "file": "",
                    "ready": False,
                }
                for block in self.top
            ]
            self.finished = []
            url = self.url or self._show().get("url", "")
        if not url:
            with self.lock:
                self.busy = False
                self.step = "error"
                self.error = "No show URL is available for the download."
            self._emit({"type": "state", "state": self.snapshot()})
            return
        self._emit({"type": "state", "state": self.snapshot()})
        threading.Thread(
            target=self._run_confirm,
            args=(url, bool(need_copy), slice_ids),
            daemon=True,
        ).start()

    def replace_clips(self, keep_ids: list[str]) -> None:
        with self.lock:
            if self.step not in {"ready_for_opus", "done", "opus"}:
                raise RuntimeError("Replace is available after downloads are ready.")
            if self.busy:
                raise RuntimeError("A job is already running.")
            if len(keep_ids) != len(set(keep_ids)):
                raise ValueError("keep_ids must be unique.")
            by_id = {
                str(item.get("clip_id") or ""): item
                for item in self.downloads
                if item.get("clip_id")
            }
            if not by_id:
                raise RuntimeError("No downloaded clips to replace.")
            unknown = [clip_id for clip_id in keep_ids if clip_id not in by_id]
            if unknown:
                raise ValueError("Unknown clip ids: " + ", ".join(unknown) + ".")
            drop_ids = [clip_id for clip_id in by_id if clip_id not in set(keep_ids)]
            if not drop_ids:
                raise RuntimeError("Uncheck at least one clip before replacing.")
            for clip_id in drop_ids:
                _delete_clip_files(self.root, clip_id, by_id[clip_id].get("file") or "")
            keep_set = set(keep_ids)
            self.top = [block for block in self.top if block.clip_id in keep_set]
            write_top_five(self.root / "top_5_manifest.txt", self.top)
            self.downloads = [
                by_id[block.clip_id] for block in self.top if block.clip_id in by_id
            ]
            self.finished = [
                item
                for item in self.finished
                if any(
                    Path(str(item.get("file") or "")).name
                    == Path(str(kept.get("file") or "")).name
                    for kept in self.downloads
                )
            ]
            self.opus_summary = None
            self.error = ""
            self.step = "review"
            self.tracker = "review"
        self._emit({"type": "state", "state": self.snapshot()})

    def goto(self, step_id: str) -> None:
        with self.lock:
            if self.busy:
                raise RuntimeError("A job is already running.")
            workflow = self._workflow()
            target = next((step for step in workflow if step["id"] == step_id), None)
            if target is None or not target.get("clickable"):
                raise RuntimeError("Only completed steps are available.")
            if step_id == "start":
                self.step = "idle"
                self.tracker = "archive"
            elif step_id in {"review", "confirm"}:
                self.step = "review"
                self.tracker = "review"
            elif step_id == "download":
                if any(item.get("ready") and item.get("file") for item in self.downloads):
                    self.step = "done"
                    self.tracker = "slice"
                else:
                    self.step = "review"
                    self.tracker = "review"
            else:
                raise RuntimeError(f"Unknown step {step_id}.")
        self._emit({"type": "state", "state": self.snapshot()})

    def run_opus(self, clip_ids: list[str]) -> None:
        with self.lock:
            if self.step not in {"ready_for_opus", "done"}:
                raise RuntimeError("Opus is available after all five clips are downloaded.")
            if self.busy:
                raise RuntimeError("A job is already running.")
            api_key = clean_api_key(os.environ.get("OPUSCLIP_API_KEY", ""))
            if not api_key:
                raise RuntimeError("Set OPUSCLIP_API_KEY in the shell that launched the desk.")
            if not any(item.get("ready") and item.get("file") for item in self.downloads):
                raise RuntimeError("Download at least one clip before Opus.")
            selected = _selected_downloads(self.downloads, clip_ids)
            if not selected:
                raise RuntimeError("Select at least one downloaded clip for Opus.")
            self.busy = True
            self.error = ""
            self.step = "opus"
            self.tracker = "opus"
            self.opus_summary = None
            self.finished = [
                {
                    "file": item["file"].replace("clips/raw/", "clips/finished/"),
                    "ready": False,
                    "percent": 0.0,
                }
                for item in selected
                if item.get("file")
            ]
            ids = [str(item["clip_id"]) for item in selected]
            url = self.url or self._show().get("url", "") or "https://www.youtube.com/watch?v=local"
        self._emit({"type": "state", "state": self.snapshot()})
        threading.Thread(target=self._run_opus, args=(url, ids, api_key), daemon=True).start()

    def _run_start(self) -> None:
        code = self._run_cli([self.url, "--through", "ranker"], phase="start")
        with self.lock:
            self.busy = False
            if code != 0:
                self.step = "error"
                self.error = self.error or f"Pipeline exited {code}."
            else:
                self._load_existing_manifests()
        self._emit({"type": "state", "state": self.snapshot()})

    def _run_confirm(self, url: str, fill_publish_copy: bool, slice_ids: list[str]) -> None:
        if fill_publish_copy:
            self._append_log("Filling Description and Comment Question for the confirmed top 5.")
            code = self._run_cli(
                [url, "--from", "ranker", "--keep-clips"],
                phase="publish",
            )
            if code != 0:
                with self.lock:
                    self.busy = False
                    self.step = "error"
                    self.error = self.error or f"Publish-copy ranker exited {code}."
                self._emit({"type": "state", "state": self.snapshot()})
                return
            with self.lock:
                self.top = read_blocks(self.root / "top_5_manifest.txt")
                ready_by_id = {
                    str(item["clip_id"]): item
                    for item in self.downloads
                    if item.get("clip_id") and item.get("ready") and item.get("file")
                }
                self.downloads = [
                    dict(ready_by_id[block.clip_id])
                    if block.clip_id in ready_by_id
                    else {
                        "clip_id": block.clip_id,
                        "title": block.title,
                        "percent": 0.0,
                        "file": "",
                        "ready": False,
                    }
                    for block in self.top
                ]
            self._emit({"type": "state", "state": self.snapshot()})
        code = self._run_cli([url, "--from", "broll"], phase="broll")
        if code != 0:
            with self.lock:
                self.busy = False
                self.step = "error"
                self.error = self.error or f"B-roll exited {code}."
            self._emit({"type": "state", "state": self.snapshot()})
            return
        if not slice_ids:
            with self.lock:
                self.busy = False
                self._mark_downloads_ready()
                self.step = "done"
                self.tracker = "slice"
            self._emit({"type": "state", "state": self.snapshot()})
            return
        with self.lock:
            self.tracker = "slice"
            self.step = "downloading"
            self._current_download = None
        self._emit({"type": "state", "state": self.snapshot()})
        slice_args = [url, "--from", "slice"]
        if len(slice_ids) < 5:
            slice_args.extend(["--clips", ",".join(slice_ids)])
        code = self._run_cli(slice_args, phase="slice")
        with self.lock:
            self.busy = False
            if code != 0:
                self.step = "error"
                self.error = self.error or f"Download exited {code}."
            else:
                self._mark_downloads_ready()
                self.step = "done"
                self.tracker = "slice"
        self._emit({"type": "state", "state": self.snapshot()})

    def _run_opus(self, url: str, clip_ids: list[str], api_key: str) -> None:
        before: dict[str, Any] | None = None
        try:
            before = read_usage(api_key=api_key)
        except Exception as exc:
            self._append_log(f"Could not read Opus usage before run: {exc}")
        # Child process inherits the shell env; rewrite a cleaned key for this run.
        os.environ["OPUSCLIP_API_KEY"] = api_key
        args = [url, "--from", "opus", "--clips", ",".join(clip_ids)]
        code = self._run_cli(args, phase="opus")
        summary: dict[str, Any] | None = None
        if code == 0:
            try:
                after = read_usage(api_key=api_key)
                delta = usage_delta(before or {}, after) if before else {
                    "uncapped": bool(after.get("uncapped")),
                    "credits_used": None,
                    "credits_remaining": (
                        None
                        if after.get("uncapped")
                        else (after.get("monthly") or {}).get("remaining")
                    ),
                    "reset_at": (after.get("monthly") or {}).get("reset_at"),
                }
                summary = {
                    "clips": len(clip_ids),
                    "clip_ids": list(clip_ids),
                    **delta,
                }
            except Exception as exc:
                self._append_log(f"Could not read Opus usage after run: {exc}")
                summary = {"clips": len(clip_ids), "clip_ids": list(clip_ids)}
        with self.lock:
            self.busy = False
            if code != 0:
                self.step = "error"
                self.error = self.error or f"Opus exited {code}."
            else:
                self._mark_finished_ready()
                self.step = "done"
                self.tracker = "opus"
                self.opus_summary = summary
        self._emit({"type": "state", "state": self.snapshot()})

    def _run_cli(self, args: list[str], *, phase: str) -> int:
        command = [sys.executable, "-m", "pipeline.cli", *args]
        env = os.environ.copy()
        path = env.get("PYTHONPATH", "")
        env["PYTHONPATH"] = str(self.root) if not path else f"{self.root}{os.pathsep}{path}"
        self._append_log(f"$ {' '.join(command)}")
        process = subprocess.Popen(
            command,
            cwd=self.root,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            bufsize=1,
            env=env,
        )
        with self.lock:
            self._process = process
        assert process.stdout is not None
        for line in process.stdout:
            text = line.rstrip("\n")
            self._append_log(text)
            self._handle_progress(text, phase=phase)
        return process.wait()

    def _handle_progress(self, line: str, *, phase: str) -> None:
        event = parse_progress_line(line)
        if event is None:
            if phase == "start":
                tracked = _tracker_from_line(line)
                if tracked:
                    with self.lock:
                        self.tracker = tracked
                    self._emit({"type": "state", "state": self.snapshot()})
            return
        if event["type"] == "clip_start":
            with self.lock:
                clip_id = str(event["clip_id"])
                index = next(
                    (
                        i
                        for i, item in enumerate(self.downloads)
                        if str(item.get("clip_id") or "") == clip_id
                    ),
                    None,
                )
                if index is None:
                    index = event["position"] - 1
                    while len(self.downloads) <= index:
                        self.downloads.append(
                            {
                                "clip_id": "",
                                "title": "",
                                "percent": 0.0,
                                "file": "",
                                "ready": False,
                            }
                        )
                self._current_download = index
                if 0 <= index < len(self.downloads):
                    self.downloads[index].update(
                        {
                            "clip_id": clip_id,
                            "title": event["title"],
                            "percent": 0.0,
                            "ready": False,
                        }
                    )
                self.tracker = "slice"
                self.step = "downloading"
            self._emit({"type": "download", **event, "state": self.snapshot()})
            return
        if event["type"] == "clip_progress":
            with self.lock:
                index = self._current_download
                if index is not None and 0 <= index < len(self.downloads):
                    self.downloads[index]["percent"] = event["percent"]
            self._emit({"type": "download", **event, "state": self.snapshot()})
            return
        if event["type"] == "opus_saved":
            with self.lock:
                path = event["file"]
                for item in self.finished:
                    if item["file"].endswith(Path(path).name) or item["file"] == path:
                        item["file"] = path
                        item["ready"] = True
                        item["percent"] = 100.0
                        break
                else:
                    self.finished.append({"file": path, "ready": True, "percent": 100.0})
            self._emit({"type": "opus", **event, "state": self.snapshot()})
            return
        if event["type"] in {"opus_upload", "opus_project"}:
            with self.lock:
                name = event.get("file", "")
                for item in self.finished:
                    if Path(item["file"]).name == name or item["file"].endswith(name):
                        item["percent"] = 30.0 if event["type"] == "opus_upload" else 60.0
                        break
            self._emit({"type": "opus", **event, "state": self.snapshot()})

    def _downloads_snapshot(self) -> list[dict[str, Any]]:
        by_id = {block.clip_id: block for block in self.top}
        rows: list[dict[str, Any]] = []
        for item in self.downloads:
            row = dict(item)
            block = by_id.get(str(item.get("clip_id") or ""))
            if block:
                data = block.as_dict()
                row["overlay"] = str(data.get("overlay") or "")
                row["description"] = str(data.get("description") or "")
                row["comment_question"] = str(data.get("comment_question") or "")
            else:
                row.setdefault("overlay", "")
                row.setdefault("description", "")
                row.setdefault("comment_question", "")
            rows.append(row)
        return rows

    def _mark_downloads_ready(self) -> None:
        raw = self.root / "clips" / "raw"
        for index, block in enumerate(self.top):
            if index >= len(self.downloads):
                self.downloads.append(
                    {
                        "clip_id": block.clip_id,
                        "title": block.title,
                        "percent": 100.0,
                        "file": "",
                        "ready": False,
                    }
                )
            matches = sorted(raw.glob(f"*_{block.clip_id}_*.mp4"))
            if not matches:
                matches = sorted(raw.glob("*.mp4"))
                matches = [path for path in matches if f"_{block.clip_id}_" in path.name]
            item = self.downloads[index]
            item["clip_id"] = block.clip_id
            item["title"] = block.title
            if matches:
                item["file"] = str(matches[0].relative_to(self.root))
                item["percent"] = 100.0
                item["ready"] = True

    def _mark_finished_ready(self) -> None:
        finished = self.root / "clips" / "finished"
        for item in self.downloads:
            name = Path(item.get("file") or "").name
            if not name:
                continue
            path = finished / name
            entry = next((row for row in self.finished if Path(row["file"]).name == name), None)
            if entry is None:
                entry = {"file": f"clips/finished/{name}", "ready": False, "percent": 0.0}
                self.finished.append(entry)
            if path.is_file() and path.stat().st_size > 0:
                entry["file"] = f"clips/finished/{name}"
                entry["ready"] = True
                entry["percent"] = 100.0

    def _show(self) -> dict[str, str]:
        if self.step == "idle" and not self.url:
            source = self.root / "source.json"
            pending = self.root / "pending_source.json"
            if not source.is_file() and not pending.is_file():
                return {}
        try:
            return load_source(self.root)
        except Exception:
            pending = self.root / "pending_source.json"
            if pending.is_file():
                try:
                    return json.loads(pending.read_text(encoding="utf-8"))
                except json.JSONDecodeError:
                    return {}
            return {}

    def _list_dir(self, folder: Path, suffix: str) -> list[str]:
        if not folder.is_dir():
            return []
        return sorted(path.name for path in folder.glob(f"*{suffix}") if path.is_file())

    def _append_log(self, line: str) -> None:
        with self.lock:
            self.log.append(line)
            if len(self.log) > 400:
                self.log = self.log[-400:]
        self._emit({"type": "log", "line": line})

    def _emit(self, event: dict[str, Any]) -> None:
        self.events.put(event)


DESK = Desk()


def _selected_downloads(downloads: list[dict[str, Any]], clip_ids: list[str]) -> list[dict[str, Any]]:
    if not clip_ids:
        return []
    if len(clip_ids) != len(set(clip_ids)):
        raise ValueError("clip_ids must be unique.")
    by_id = {
        str(item.get("clip_id") or ""): item
        for item in downloads
        if item.get("clip_id") and item.get("ready") and item.get("file")
    }
    missing = [clip_id for clip_id in clip_ids if clip_id not in by_id]
    if missing:
        raise ValueError("Unknown or unfinished clip ids: " + ", ".join(missing) + ".")
    return [by_id[clip_id] for clip_id in clip_ids]


def _delete_clip_files(root: Path, clip_id: str, raw_file: str) -> None:
    raw_name = Path(raw_file).name if raw_file else ""
    raw_dir = root / "clips" / "raw"
    finished_dir = root / "clips" / "finished"
    if raw_name:
        for folder in (raw_dir, finished_dir):
            path = folder / raw_name
            if path.is_file():
                path.unlink()
    for path in raw_dir.glob(f"*_{clip_id}_*.mp4"):
        path.unlink(missing_ok=True)
    for path in finished_dir.glob(f"*_{clip_id}_*.mp4"):
        path.unlink(missing_ok=True)
    broll = root / "broll" / f"{clip_id}.txt"
    if broll.is_file():
        broll.unlink()


def _tracker_from_line(line: str) -> str | None:
    lower = line.lower()
    if "archived" in lower or "no top_5_manifest" in lower:
        return "archive"
    if "wrote" in lower and "transcript" in lower:
        return "captions"
    if lower.startswith("archivist ") or "archivist agent_id=" in lower:
        return "archivist"
    if lower.startswith("editor-") or "editor-" in lower and "agent_id=" in lower:
        return "editors"
    if "candidates_manifest" in lower:
        return "editors"
    if lower.startswith("ranker ") or "ranker agent_id=" in lower:
        return "ranker"
    return None


class Handler(BaseHTTPRequestHandler):
    server_version = "VideoClipperDesk/1.0"

    def log_message(self, format: str, *args: object) -> None:
        sys.stderr.write("%s - %s\n" % (self.address_string(), format % args))

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path
        query = parse_qs(parsed.query)
        if path in {"/", "/index.html"}:
            return self._file(Path(__file__).with_name("static") / "index.html", "text/html; charset=utf-8")
        if path == "/api/state":
            return self._json(DESK.snapshot())
        if path == "/api/events":
            return self._events()
        if path == "/api/post/auth":
            return self._json({"ok": True, **auth_status(DESK.root)})
        if path == "/api/post/dir":
            return self._json({"ok": True, "dir": load_post_dir(DESK.root)})
        if path == "/api/post/videos":
            directory = (query.get("dir") or [""])[0].strip() or load_post_dir(DESK.root)
            if not directory:
                return self._error(400, "Choose a directory with finished video clips.")
            try:
                videos = list_post_videos_from_manifest(DESK.root, directory)
                save_post_dir(DESK.root, directory)
            except YouTubePostError as exc:
                return self._error(400, str(exc))
            return self._json({"ok": True, "dir": directory, "videos": videos})
        if path == "/media/post":
            directory = (query.get("dir") or [""])[0].strip() or load_post_dir(DESK.root)
            video_path = (query.get("path") or [""])[0].strip()
            if not directory or not video_path:
                return self._error(400, "dir and path are required.")
            try:
                target = resolve_media_path(directory, video_path)
            except YouTubePostError as exc:
                return self._error(400, str(exc))
            mime = mimetypes.guess_type(str(target))[0] or "video/mp4"
            return self._file(target, mime)
        if path == "/media/post-thumb":
            name = (query.get("file") or [""])[0].strip()
            if not name:
                return self._error(400, "file is required.")
            try:
                target = resolve_thumbnail_file(DESK.root, name)
            except YouTubePostError as exc:
                return self._error(400, str(exc))
            return self._file(target, "image/jpeg")
        if path == "/api/post/thumbnail":
            directory = (query.get("dir") or [""])[0].strip() or load_post_dir(DESK.root)
            video_path = (query.get("path") or [""])[0].strip()
            if not directory or not video_path:
                return self._error(400, "dir and path are required.")
            try:
                video = resolve_media_path(directory, video_path)
                image = extract_thumbnail(DESK.root, video, at=THUMBNAIL_AT_SECONDS)
            except YouTubePostError as exc:
                return self._error(400, str(exc))
            return self._json(
                {
                    "ok": True,
                    "at": THUMBNAIL_AT_SECONDS,
                    "file": image.name,
                    "path": str(image),
                    "url": f"/media/post-thumb?file={image.name}",
                }
            )
        if path.startswith("/media/raw/"):
            return self._media(DESK.root / "clips" / "raw", path.split("/media/raw/", 1)[1])
        if path.startswith("/media/finished/"):
            return self._media(DESK.root / "clips" / "finished", path.split("/media/finished/", 1)[1])
        if path.startswith("/files/archive/"):
            return self._text_file(DESK.root / "archive", path.split("/files/archive/", 1)[1])
        if path.startswith("/files/broll/"):
            return self._text_file(DESK.root / "broll", path.split("/files/broll/", 1)[1])
        if path == "/files/transcript":
            return self._file(DESK.root / "transcript.txt", "text/plain; charset=utf-8")
        if path.startswith("/static/"):
            name = path.split("/static/", 1)[1]
            if not _SAFE_NAME.match(name):
                return self._error(404, "Not found")
            target = Path(__file__).with_name("static") / name
            mime = mimetypes.guess_type(str(target))[0] or "application/octet-stream"
            return self._file(target, mime)
        self._error(404, "Not found")

    def do_POST(self) -> None:
        parsed = urlparse(self.path)
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b"{}"
        try:
            payload = json.loads(raw.decode("utf-8") or "{}")
        except json.JSONDecodeError:
            return self._error(400, "Body must be JSON.")
        try:
            if parsed.path == "/api/start":
                DESK.start(str(payload.get("url") or ""))
            elif parsed.path == "/api/new-project":
                DESK.new_project()
            elif parsed.path == "/api/swap":
                DESK.swap(str(payload.get("top_id") or ""), str(payload.get("candidate_id") or ""))
            elif parsed.path == "/api/top":
                ids = payload.get("clip_ids") or []
                if not isinstance(ids, list) or not all(isinstance(item, str) for item in ids):
                    raise ValueError("clip_ids must be a list of strings.")
                DESK.set_top(ids)
            elif parsed.path == "/api/clear":
                DESK.clear_top()
            elif parsed.path == "/api/custom-clip":
                clip_id = payload.get("clip_id")
                DESK.save_custom_clip(
                    str(payload.get("start") or ""),
                    str(payload.get("end") or ""),
                    None if clip_id in (None, "") else str(clip_id),
                )
            elif parsed.path == "/api/confirm":
                DESK.confirm()
            elif parsed.path == "/api/opus":
                ids = payload.get("clip_ids") or []
                if not isinstance(ids, list) or not all(isinstance(item, str) for item in ids):
                    raise ValueError("clip_ids must be a list of strings.")
                DESK.run_opus(ids)
            elif parsed.path == "/api/replace":
                ids = payload.get("keep_ids") or []
                if not isinstance(ids, list) or not all(isinstance(item, str) for item in ids):
                    raise ValueError("keep_ids must be a list of strings.")
                DESK.replace_clips(ids)
            elif parsed.path == "/api/goto":
                DESK.goto(str(payload.get("step") or ""))
            elif parsed.path == "/api/post/dir":
                directory = str(payload.get("dir") or "").strip()
                if not directory:
                    raise ValueError("dir is required.")
                if not Path(directory).expanduser().is_dir():
                    raise ValueError(f"Directory not found: {directory}")
                saved = save_post_dir(DESK.root, directory)
                return self._json({"ok": True, "dir": saved})
            elif parsed.path == "/api/post/browse":
                initial = str(payload.get("dir") or "").strip() or load_post_dir(DESK.root)
                directory = pick_directory(initial=initial)
                saved = save_post_dir(DESK.root, directory)
                return self._json({"ok": True, "dir": saved})
            elif parsed.path == "/api/post/auth":
                get_credentials(DESK.root, interactive=True)
                return self._json({"ok": True, **auth_status(DESK.root)})
            elif parsed.path == "/api/post/youtube":
                directory = str(payload.get("dir") or "").strip() or load_post_dir(DESK.root)
                thumb = str(payload.get("thumbnail") or "").strip()
                result = upload_video(
                    DESK.root,
                    path=str(payload.get("path") or ""),
                    title=str(payload.get("title") or ""),
                    description=str(payload.get("description") or ""),
                    directory=directory or None,
                    thumbnail=thumb or None,
                    thumbnail_at=THUMBNAIL_AT_SECONDS,
                )
                return self._json({"ok": True, **result})
            elif parsed.path == "/api/post/comment":
                result = post_comment(
                    DESK.root,
                    video_id=str(payload.get("video_id") or ""),
                    text=str(payload.get("text") or ""),
                )
                return self._json({"ok": True, **result})
            elif parsed.path == "/api/post/archive":
                directory = str(payload.get("dir") or "").strip() or load_post_dir(DESK.root)
                if not directory:
                    raise ValueError("dir is required.")
                result = archive_posted_video(
                    directory=directory,
                    path=str(payload.get("path") or ""),
                )
                return self._json({"ok": True, **result})
            else:
                return self._error(404, "Not found")
        except (RuntimeError, ValueError, YouTubePostError) as exc:
            return self._error(400, str(exc))
        self._json({"ok": True, "state": DESK.snapshot()})

    def _events(self) -> None:
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "keep-alive")
        self.end_headers()
        try:
            self.wfile.write(
                b"data: " + json.dumps({"type": "state", "state": DESK.snapshot()}).encode() + b"\n\n"
            )
            self.wfile.flush()
            while True:
                try:
                    event = DESK.events.get(timeout=15)
                except queue.Empty:
                    self.wfile.write(b": ping\n\n")
                    self.wfile.flush()
                    continue
                self.wfile.write(b"data: " + json.dumps(event).encode() + b"\n\n")
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            # Browser closed the EventSource (refresh, navigation, or tab close).
            return

    def _json(self, payload: dict[str, Any], status: int = 200) -> None:
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _error(self, status: int, message: str) -> None:
        self._json({"ok": False, "error": message}, status=status)

    def _file(self, path: Path, content_type: str) -> None:
        if not path.is_file():
            return self._error(404, "Not found")
        data = path.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _media(self, folder: Path, name: str) -> None:
        name = unquote(name)
        if not _SAFE_NAME.match(name):
            return self._error(404, "Not found")
        path = folder / name
        if not path.is_file():
            return self._error(404, "Not found")
        data = path.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", "video/mp4")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _text_file(self, folder: Path, name: str) -> None:
        name = unquote(name)
        if not _SAFE_NAME.match(name):
            return self._error(404, "Not found")
        path = folder / name
        if not path.is_file():
            return self._error(404, "Not found")
        self._file(path, "text/plain; charset=utf-8")


def main(argv: list[str] | None = None) -> None:
    args = argv if argv is not None else sys.argv[1:]
    port = PORT
    if args:
        port = int(args[0])
    server = ThreadingHTTPServer((HOST, port), Handler)
    print(f"Review desk at http://{HOST}:{port}/", flush=True)
    if not os.environ.get("CURSOR_API_KEY", "").strip():
        print("Warning: CURSOR_API_KEY is not set in this shell.", flush=True)
    if not (DESK.root / "client_secret.json").is_file() and not os.environ.get(
        "YOUTUBE_CLIENT_SECRETS", ""
    ).strip():
        print(
            "Warning: client_secret.json not found. Post → Connect YouTube needs it.",
            flush=True,
        )
    print("Start the desk from the activated venv so CURSOR_API_KEY is exported.", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.", flush=True)


if __name__ == "__main__":
    main()
