"""Send the already cut MP4s to OpusClip and download the finished files.

Curation stays off. Opus captions and reframes each file; it does not pick new moments.
"""

from __future__ import annotations

import json
import ssl
import sys
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any, Callable

API_ROOT = "https://api.opus.pro/api"
TEMPLATE_NAME = "Preset template 2"  # cmti3trh00067p7bilvrrzrjs
MAX_CONCURRENT = 4
_DONE = "COMPLETE"
_STALLED = "STALLED"
_QUOTE_CHARS = "'\"“”‘’"


class OpusError(Exception):
    """OpusClip rejected a finish step, or the finished file never arrived."""


def clean_api_key(raw: str) -> str:
    """Strip whitespace and pasted curly/straight quotes from an API key."""
    return "".join(raw.split()).strip(_QUOTE_CHARS)


class UrlLibHttp:
    """HTTPS calls for the Opus API and the signed upload URL."""

    def request(
        self,
        method: str,
        url: str,
        *,
        headers: dict[str, str],
        body: bytes | None,
    ) -> tuple[int, dict[str, str], bytes]:
        request = urllib.request.Request(url, data=body, headers=headers, method=method)
        try:
            with urllib.request.urlopen(request, timeout=180, context=_ssl_context()) as response:
                return response.status, _header_map(response.headers), response.read()
        except urllib.error.HTTPError as exc:
            return exc.code, _header_map(exc.headers), exc.read()

    def download(self, url: str, dest: Path) -> None:
        request = urllib.request.Request(url, method="GET")
        with urllib.request.urlopen(request, timeout=300, context=_ssl_context()) as response:
            dest.parent.mkdir(parents=True, exist_ok=True)
            with dest.open("wb") as handle:
                while True:
                    chunk = response.read(1024 * 1024)
                    if not chunk:
                        break
                    handle.write(chunk)


def finish_clips(
    root: Path,
    *,
    api_key: str,
    clip_ids: list[str] | None = None,
    template_name: str = TEMPLATE_NAME,
    http: Any | None = None,
    sleep: Callable[[float], None] = time.sleep,
    timeout: float = 20 * 60,
    interval: float = 10,
    max_concurrent: int = MAX_CONCURRENT,
    now: Callable[[], float] = time.monotonic,
) -> list[dict[str, str]]:
    """Upload clips/raw MP4s, wait for the render, and save clips/finished.

    When clip_ids is set, only matching raw files are finished.
    """
    sources = raw_clip_paths(root, clip_ids=clip_ids)
    if not sources:
        if clip_ids:
            wanted = ", ".join(clip_ids)
            raise OpusError(f"No clips/raw MP4s matched clip ids {wanted}.")
        raise OpusError("clips/raw has no MP4s. Run --from slice first.")
    client = OpusClient(api_key, http or UrlLibHttp(), sleep=sleep)
    template_id, found_name = choose_template(client.templates(), template_name)
    print(f"Opus template {found_name} ({template_id})", file=sys.stderr, flush=True)
    phases: list[dict[str, str]] = []
    failures: list[str] = []
    workers = max(1, min(max_concurrent, len(sources)))
    with ThreadPoolExecutor(max_workers=workers) as pool:
        jobs = {
            pool.submit(
                _finish_one,
                client,
                root,
                path,
                template_id,
                sleep=sleep,
                timeout=timeout,
                interval=interval,
                now=now,
            ): path
            for path in sources
        }
        for job in as_completed(jobs):
            path = jobs[job]
            try:
                phases.append(job.result())
            except OpusError as exc:
                failures.append(f"{path.name}: {exc}")
    if failures:
        saved = ", ".join(item["file"] for item in phases) or "none"
        raise OpusError("Opus finish failed. Saved " + saved + ". " + " ".join(failures))
    return phases


def raw_clip_paths(root: Path, *, clip_ids: list[str] | None = None) -> list[Path]:
    """Return sorted clips/raw MP4s, optionally filtered to clip ids."""
    sources = sorted((root / "clips" / "raw").glob("*.mp4"))
    if not clip_ids:
        return sources
    wanted = list(dict.fromkeys(clip_ids))
    matched: list[Path] = []
    missing: list[str] = []
    for clip_id in wanted:
        hits = [path for path in sources if f"_{clip_id}_" in path.name]
        if not hits:
            missing.append(clip_id)
            continue
        matched.extend(hits)
    if missing:
        raise OpusError("No clips/raw MP4s for clip ids " + ", ".join(missing) + ".")
    return matched


def choose_template(templates: list[dict[str, Any]], wanted: str) -> tuple[str, str]:
    """Match a brand template by its display name. Hyphens and case do not matter."""
    target = _norm(wanted)
    matches = [
        (str(template_id), str(name))
        for template_id, name in (_template_identity(item) for item in templates)
        if template_id and (_norm(name) == target or _norm(str(template_id)) == target)
    ]
    if len(matches) == 1:
        return matches[0]
    found = ", ".join(sorted({str(item.get("name") or "") for item in templates if item.get("name")}))
    if len(matches) > 1:
        raise OpusError(f"More than one brand template matches {wanted!r}. Found: {found}.")
    raise OpusError(f"No brand template named {wanted!r}. Found: {found or 'none'}.")


class OpusClient:
    def __init__(self, api_key: str, http: Any, *, sleep: Callable[[float], None] = time.sleep) -> None:
        self._api_key = api_key
        self._http = http
        self._sleep = sleep

    def templates(self) -> list[dict[str, Any]]:
        payload = self._json("GET", f"{API_ROOT}/brand-templates?q=mine")
        return _as_list(payload, "brand templates")

    def usage(self) -> dict[str, Any]:
        payload = self._json("GET", f"{API_ROOT}/api-usage?q=mine")
        if not isinstance(payload, dict):
            raise OpusError("Opus api-usage returned an unexpected payload.")
        return payload

    def upload(self, path: Path) -> str:
        link = self._json("POST", f"{API_ROOT}/upload-links-v2", {"usecase": "LocalUpload"})
        upload_url = str(link.get("url") or "")
        upload_id = str(link.get("uploadId") or "")
        required = link.get("requiredHeaders") or {}
        if not upload_url or not upload_id or not isinstance(required, dict):
            raise OpusError(f"Upload link for {path.name} did not include a url, uploadId, and requiredHeaders.")
        headers = {str(key): str(value) for key, value in required.items()}
        headers["Content-Length"] = "0"
        status, response_headers, _ = self._http.request("POST", upload_url, headers=headers, body=None)
        if status not in {200, 201}:
            raise OpusError(f"Upload session for {path.name} returned {status}.")
        location = _header(response_headers, "location")
        if not location:
            raise OpusError(f"Upload session for {path.name} did not return a location.")
        status, _, _ = self._http.request(
            "PUT",
            location,
            headers={"Content-Type": "application/octet-stream"},
            body=path.read_bytes(),
        )
        if status not in {200, 201}:
            raise OpusError(f"Upload of {path.name} returned {status}.")
        return upload_id

    def create_project(self, upload_id: str, template_id: str) -> str:
        payload = self._json(
            "POST",
            f"{API_ROOT}/clip-projects",
            {
                "videoUrl": upload_id,
                "brandTemplateId": template_id,
                "curationPref": {"skipCurate": True},
                "importPref": {"sourceLang": "en"},
            },
        )
        project_id = str(payload.get("projectId") or payload.get("id") or "")
        if not project_id:
            raise OpusError("Opus created a project without an id.")
        return project_id

    def project(self, project_id: str) -> dict[str, Any]:
        payload = self._json("GET", f"{API_ROOT}/clip-projects/{project_id}")
        if not isinstance(payload, dict):
            raise OpusError(f"Project {project_id} returned an unexpected status.")
        return payload

    def clips(self, project_id: str) -> list[dict[str, Any]]:
        payload = self._json(
            "GET",
            f"{API_ROOT}/exportable-clips?q=findByProjectId&projectId={project_id}",
        )
        return _as_list(payload, f"clips for {project_id}")

    def clip(self, clip_id: str) -> dict[str, Any]:
        payload = self._json("GET", f"{API_ROOT}/exportable-clips/{clip_id}")
        if isinstance(payload, list):
            payload = payload[0] if payload else {}
        if not isinstance(payload, dict):
            raise OpusError(f"Clip {clip_id} returned an unexpected export.")
        return payload

    def download(self, url: str, dest: Path) -> None:
        self._http.download(url, dest)

    def _json(self, method: str, url: str, body: dict[str, Any] | None = None) -> Any:
        status, _, raw = self._send(method, url, body)
        payload = _decode(raw)
        if status >= 400:
            raise OpusError(_error_message(status, payload))
        if isinstance(payload, dict) and isinstance(payload.get("data"), (dict, list)):
            return payload["data"]
        return payload

    def _send(self, method: str, url: str, body: dict[str, Any] | None) -> tuple[int, dict[str, str], bytes]:
        encoded = None if body is None else json.dumps(body).encode("utf-8")
        headers = {
            "Authorization": f"Bearer {self._api_key}",
            "Accept": "application/json",
        }
        if encoded is not None:
            headers["Content-Type"] = "application/json"
        for attempt in range(6):
            status, response_headers, raw = self._http.request(method, url, headers=headers, body=encoded)
            if status == 429 and _header(response_headers, "x-cap-reason") == "concurrent" and attempt < 5:
                self._sleep(min(60, 5 * (attempt + 1)))
                continue
            return status, response_headers, raw
        raise OpusError("Opus is still at its concurrent project limit.")


def read_usage(*, api_key: str, http: Any | None = None) -> dict[str, Any]:
    """Return the org's monthly credit usage from Opus."""
    return OpusClient(clean_api_key(api_key), http or UrlLibHttp()).usage()


def usage_delta(before: dict[str, Any], after: dict[str, Any]) -> dict[str, Any]:
    """Summarize credits spent between two api-usage snapshots."""
    if before.get("uncapped") or after.get("uncapped"):
        return {"uncapped": True, "credits_used": None, "credits_remaining": None}
    before_monthly = before.get("monthly") if isinstance(before.get("monthly"), dict) else {}
    after_monthly = after.get("monthly") if isinstance(after.get("monthly"), dict) else {}
    before_remaining = before_monthly.get("remaining")
    after_remaining = after_monthly.get("remaining")
    used = None
    if isinstance(before_remaining, (int, float)) and isinstance(after_remaining, (int, float)):
        used = max(0, int(before_remaining) - int(after_remaining))
    remaining = int(after_remaining) if isinstance(after_remaining, (int, float)) else None
    return {
        "uncapped": False,
        "credits_used": used,
        "credits_remaining": remaining,
        "reset_at": after_monthly.get("reset_at"),
    }


def _finish_one(
    client: OpusClient,
    root: Path,
    path: Path,
    template_id: str,
    *,
    sleep: Callable[[float], None],
    timeout: float,
    interval: float,
    now: Callable[[], float],
) -> dict[str, str]:
    print(f"uploading {path.name}", file=sys.stderr, flush=True)
    upload_id = client.upload(path)
    project_id = client.create_project(upload_id, template_id)
    print(f"project {project_id} for {path.name}", file=sys.stderr, flush=True)
    export_url = _wait_for_export(
        client,
        project_id,
        path.name,
        sleep=sleep,
        timeout=timeout,
        interval=interval,
        now=now,
    )
    dest = root / "clips" / "finished" / path.name
    client.download(export_url, dest)
    print(f"saved {dest.relative_to(root)}", file=sys.stderr, flush=True)
    return {
        "role": "opus",
        "status": "finished",
        "source": str(path.relative_to(root)),
        "file": str(dest.relative_to(root)),
        "project_id": project_id,
        "template_id": template_id,
    }


def _wait_for_export(
    client: OpusClient,
    project_id: str,
    name: str,
    *,
    sleep: Callable[[float], None],
    timeout: float,
    interval: float,
    now: Callable[[], float],
) -> str:
    deadline = now() + timeout
    while True:
        project = client.project(project_id)
        stage = str(project.get("stage") or "")
        if stage == _STALLED:
            detail = project.get("error") or "Opus reported no error message."
            raise OpusError(f"{name} stalled. {detail}")
        if stage == _DONE:
            break
        if now() >= deadline:
            raise OpusError(f"{name} is still {stage or 'unfinished'} after {int(timeout)}s.")
        sleep(interval)
    clips = client.clips(project_id)
    if len(clips) != 1:
        raise OpusError(f"{name} produced {len(clips)} clips. Curation was off, so one file should come back.")
    clip_id = str(clips[0].get("id") or "")
    if not clip_id:
        raise OpusError(f"{name} finished without a clip id.")
    while True:
        clip = client.clip(clip_id)
        pending = (clip.get("renderAsVideoFile") or {}).get("pending") is True
        export_url = clip.get("uriForExport")
        if isinstance(export_url, str) and export_url and not pending:
            return export_url
        if not pending and not export_url:
            raise OpusError(f"{name} finished without an HD download URL.")
        if now() >= deadline:
            raise OpusError(f"{name} is still rendering after {int(timeout)}s.")
        sleep(interval)


def _template_identity(item: dict[str, Any]) -> tuple[str, str]:
    template_id = item.get("templateId") or item.get("brandTemplateId") or item.get("id") or ""
    name = item.get("name") or item.get("templateName") or ""
    return str(template_id), str(name)


def _norm(value: str) -> str:
    return " ".join(value.lower().replace("-", " ").replace("_", " ").split())


def _as_list(payload: Any, label: str) -> list[dict[str, Any]]:
    if isinstance(payload, list):
        rows = payload
    elif isinstance(payload, dict) and isinstance(payload.get("list"), list):
        rows = payload["list"]
    else:
        raise OpusError(f"Unexpected {label} response.")
    if not all(isinstance(row, dict) for row in rows):
        raise OpusError(f"Unexpected {label} response.")
    return rows


def _decode(raw: bytes) -> Any:
    if not raw:
        return {}
    try:
        return json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise OpusError("Opus returned a response that was not JSON.") from exc


def _error_message(status: int, payload: Any) -> str:
    if isinstance(payload, dict) and payload.get("code") == "API_MONTHLY_CAP_REACHED":
        reset = payload.get("reset_at") or "the first day of next month"
        return f"Opus monthly API cap reached. Access resumes {reset}."
    if status == 429:
        return "Opus rate limit reached."
    message = ""
    if isinstance(payload, dict):
        message = str(payload.get("message") or payload.get("error") or "")
    detail = f" {message}" if message else ""
    return f"Opus returned {status}.{detail}"


def _header(headers: dict[str, str], name: str) -> str:
    for key, value in headers.items():
        if key.lower() == name:
            return value
    return ""


def _header_map(headers: Any) -> dict[str, str]:
    return {key: value for key, value in headers.items()}


def _ssl_context() -> ssl.SSLContext:
    try:
        import certifi
    except ImportError:
        return ssl.create_default_context()
    return ssl.create_default_context(cafile=certifi.where())
