import json
import threading
from pathlib import Path

import pytest

from pipeline.opus import OpusError, choose_template, clean_api_key, finish_clips, usage_delta


def test_template_name_ignores_case_and_hyphens():
    templates = [
        {"templateId": "other", "name": "Karaoke"},
        {"templateId": "tpl_1", "name": "Preset-Template_1"},
    ]
    assert choose_template(templates, "preset template 1") == ("tpl_1", "Preset-Template_1")


def test_missing_template_names_what_exists():
    with pytest.raises(OpusError, match="Karaoke"):
        choose_template([{"templateId": "k", "name": "Karaoke"}], "preset template 1")


def test_finish_uploads_without_curation_and_downloads_the_file(tmp_path: Path):
    source = tmp_path / "clips" / "raw" / "01_clip.mp4"
    source.parent.mkdir(parents=True)
    source.write_bytes(b"video-bytes")
    http = ScriptedHttp()

    phases = finish_clips(tmp_path, api_key="sk-test", http=http, sleep=lambda _seconds: None)

    assert phases == [
        {
            "role": "opus",
            "status": "finished",
            "source": "clips/raw/01_clip.mp4",
            "file": "clips/finished/01_clip.mp4",
            "project_id": "P1",
            "template_id": "tpl_2",
        }
    ]
    assert (tmp_path / "clips" / "finished" / "01_clip.mp4").read_bytes() == b"finished"
    project = json.loads(_call(http, "POST", "/clip-projects")[3])
    assert project["videoUrl"] == "up_1"
    assert project["brandTemplateId"] == "tpl_2"
    assert project["curationPref"] == {"skipCurate": True}
    upload = _call(http, "PUT", "https://storage.example/session")
    assert upload[3] == b"video-bytes"
    assert "Authorization" not in upload[2]
    assert _call(http, "GET", "/brand-templates")[2]["Authorization"] == "Bearer sk-test"


def test_monthly_cap_stops_before_upload(tmp_path: Path):
    source = tmp_path / "clips" / "raw" / "01_clip.mp4"
    source.parent.mkdir(parents=True)
    source.write_bytes(b"video-bytes")
    http = ScriptedHttp(templates_status=403, templates_body={"code": "API_MONTHLY_CAP_REACHED", "reset_at": "2026-12-01T00:00:00Z"})

    with pytest.raises(OpusError, match="monthly API cap"):
        finish_clips(tmp_path, api_key="sk-test", http=http, sleep=lambda _seconds: None)
    assert not any(call[0] == "PUT" for call in http.calls)


def test_stalled_project_is_an_error(tmp_path: Path):
    source = tmp_path / "clips" / "raw" / "01_clip.mp4"
    source.parent.mkdir(parents=True)
    source.write_bytes(b"video-bytes")
    http = ScriptedHttp(stage="STALLED", error="caption pass failed")

    with pytest.raises(OpusError, match="caption pass failed"):
        finish_clips(tmp_path, api_key="sk-test", http=http, sleep=lambda _seconds: None)


def test_two_clips_means_curation_ran(tmp_path: Path):
    source = tmp_path / "clips" / "raw" / "01_clip.mp4"
    source.parent.mkdir(parents=True)
    source.write_bytes(b"video-bytes")
    http = ScriptedHttp(clip_ids=["P1.CU1", "P1.CU2"])

    with pytest.raises(OpusError, match="2 clips"):
        finish_clips(tmp_path, api_key="sk-test", http=http, sleep=lambda _seconds: None)


def test_five_files_keep_four_projects_in_flight(tmp_path: Path):
    raw = tmp_path / "clips" / "raw"
    raw.mkdir(parents=True)
    for number in range(5):
        (raw / f"0{number}.mp4").write_bytes(f"video-{number}".encode())
    http = GateHttp()

    phases = finish_clips(tmp_path, api_key="sk-test", http=http, sleep=lambda _seconds: None)

    assert http.peak == 4
    assert len(phases) == 5
    assert len(list((tmp_path / "clips" / "finished").glob("*.mp4"))) == 5


def test_missing_raw_clips_fail_before_the_api(tmp_path: Path):
    with pytest.raises(OpusError, match="clips/raw"):
        finish_clips(tmp_path, api_key="sk-test", http=ScriptedHttp())


def test_clean_api_key_strips_curly_quotes_and_spaces():
    assert clean_api_key("  “sk-test”  ") == "sk-test"
    assert clean_api_key("'sk-test'") == "sk-test"


def test_usage_delta_reports_credits_spent():
    before = {"uncapped": False, "monthly": {"used": 10, "limit": 100, "remaining": 90}}
    after = {
        "uncapped": False,
        "monthly": {"used": 60, "limit": 100, "remaining": 40, "reset_at": "2026-12-01"},
    }
    assert usage_delta(before, after) == {
        "uncapped": False,
        "credits_used": 50,
        "credits_remaining": 40,
        "reset_at": "2026-12-01",
    }


def test_finish_only_selected_clip_ids(tmp_path: Path):
    raw = tmp_path / "clips" / "raw"
    raw.mkdir(parents=True)
    (raw / "01_1.1_title.mp4").write_bytes(b"one")
    (raw / "02_2.5_other.mp4").write_bytes(b"two")
    http = ScriptedHttp()

    phases = finish_clips(
        tmp_path,
        api_key="sk-test",
        clip_ids=["2.5"],
        http=http,
        sleep=lambda _seconds: None,
    )

    assert [item["source"] for item in phases] == ["clips/raw/02_2.5_other.mp4"]
    assert (tmp_path / "clips" / "finished" / "02_2.5_other.mp4").is_file()
    assert not (tmp_path / "clips" / "finished" / "01_1.1_title.mp4").exists()


class ScriptedHttp:
    def __init__(
        self,
        *,
        templates_status: int = 200,
        templates_body: object | None = None,
        stage: str = "QUEUED",
        error: str | None = None,
        clip_ids: list[str] | None = None,
    ) -> None:
        self.calls: list[tuple[str, str, dict[str, str], bytes | None]] = []
        self.templates_status = templates_status
        self.templates_body = templates_body or [
            {"templateId": "tpl_1", "name": "Preset Template 1", "isDefault": False},
            {"templateId": "tpl_2", "name": "Preset template 2", "isDefault": True},
        ]
        self.stage = stage
        self.error = error
        self.clip_ids = clip_ids or ["P1.CU1"]
        self.project_gets = 0
        self.clip_gets = 0

    def request(self, method: str, url: str, *, headers: dict[str, str], body: bytes | None):
        self.calls.append((method, url, headers, body))
        if url.endswith("/brand-templates?q=mine"):
            return self.templates_status, {}, json.dumps(self.templates_body).encode()
        if url.endswith("/upload-links-v2"):
            return self._json(
                {
                    "url": "https://storage.example/upload",
                    "uploadId": "up_1",
                    "requiredHeaders": {
                        "x-goog-resumable": "start",
                        "Content-Type": "application/octet-stream",
                    },
                }
            )
        if url == "https://storage.example/upload":
            return 201, {"Location": "https://storage.example/session"}, b""
        if url == "https://storage.example/session":
            return 200, {}, b""
        if url.endswith("/clip-projects") and method == "POST":
            return self._json({"id": "P1", "projectId": "P1"})
        if url.endswith("/clip-projects/P1"):
            self.project_gets += 1
            stage = "COMPLETE" if self.stage == "QUEUED" and self.project_gets > 1 else self.stage
            return self._json({"projectId": "P1", "stage": stage, "error": self.error})
        if "exportable-clips?q=findByProjectId" in url:
            return self._json([{"id": clip_id} for clip_id in self.clip_ids])
        if url.endswith("/exportable-clips/P1.CU1"):
            self.clip_gets += 1
            if self.clip_gets == 1:
                return self._json({"id": "P1.CU1", "renderAsVideoFile": {"pending": True}})
            return self._json(
                {
                    "id": "P1.CU1",
                    "uriForExport": "https://cdn.example/out.mp4",
                    "renderAsVideoFile": {"pending": False},
                }
            )
        raise AssertionError(url)

    def download(self, url: str, dest: Path) -> None:
        assert url == "https://cdn.example/out.mp4"
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(b"finished")

    @staticmethod
    def _json(payload: object) -> tuple[int, dict[str, str], bytes]:
        return 200, {}, json.dumps(payload).encode()


class GateHttp(ScriptedHttp):
    def __init__(self) -> None:
        super().__init__(stage="COMPLETE")
        self._lock = threading.Lock()
        self._hold = threading.Event()
        self.inside = 0
        self.peak = 0
        self.arrived = 0
        self._projects = 0

    def request(self, method: str, url: str, *, headers: dict[str, str], body: bytes | None):
        if method == "POST" and url.endswith("/clip-projects"):
            with self._lock:
                self.inside += 1
                self.peak = max(self.peak, self.inside)
                self.arrived += 1
                wave = self.arrived
                if wave == 4:
                    self._hold.set()
            if wave <= 4:
                assert self._hold.wait(timeout=5)
            with self._lock:
                self.inside -= 1
                self._projects += 1
                project_id = f"P{self._projects}"
            self.calls.append((method, url, headers, body))
            return self._json({"id": project_id, "projectId": project_id})
        if "/clip-projects/P" in url and method == "GET":
            project_id = url.rsplit("/", 1)[-1]
            return self._json({"projectId": project_id, "stage": "COMPLETE"})
        if "exportable-clips?q=findByProjectId" in url:
            project_id = url.rsplit("=", 1)[-1]
            return self._json([{"id": f"{project_id}.CU1"}])
        if "/exportable-clips/P" in url:
            return self._json(
                {
                    "id": url.rsplit("/", 1)[-1],
                    "uriForExport": "https://cdn.example/out.mp4",
                    "renderAsVideoFile": {"pending": False},
                }
            )
        return super().request(method, url, headers=headers, body=body)


def _call(http: ScriptedHttp, method: str, fragment: str):
    for call in http.calls:
        if call[0] == method and fragment in call[1]:
            return call
    raise AssertionError(f"missing {method} {fragment}")
