"""Shared test fixtures: an in-memory fake of the Stepik HTTP API and CDN (tests only)."""

from __future__ import annotations

import json
import sys
from dataclasses import replace
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlparse

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from config import Settings  # noqa: E402


class FakeResponse:
    """Minimal stand-in for ``requests.Response``."""

    def __init__(self, status: int = 200, payload: Any = None, body: bytes | None = None, headers: dict[str, str] | None = None, url: str = "") -> None:
        self.status_code = status
        self._payload = payload
        self.content = body if body is not None else json.dumps(payload).encode()
        self.headers = headers or {}
        self.url = url
        self.closed = False

    def json(self) -> Any:
        if self._payload is None:
            raise ValueError("no json")
        return self._payload

    def iter_content(self, chunk_size: int = 1024):
        for i in range(0, len(self.content), chunk_size):
            yield self.content[i : i + chunk_size]

    def close(self) -> None:
        self.closed = True


class FakeSession:
    """Routes requests to a handler and records calls."""

    def __init__(self, handler) -> None:
        self.handler = handler
        self.calls: list[dict[str, Any]] = []
        self.headers: dict[str, str] = {}

    def request(self, method, url, params=None, headers=None, timeout=None, stream=False):
        query: list[tuple[str, str]] = parse_qsl(urlparse(url).query)
        if isinstance(params, dict):
            query += [(k, str(v)) for k, v in params.items()]
        elif params:
            query += [(k, str(v)) for k, v in params]
        call = {"method": method, "url": url.split("?")[0], "query": query, "headers": headers or {}}
        self.calls.append(call)
        return self.handler(call)


class FakeStepik:
    """In-memory Stepik: 1 course → 1 section → 2 lessons → 3 steps (+ optional video step)."""

    BASE = "https://stepik.org"

    def __init__(self) -> None:
        self.courses = {
            10: {"id": 10, "title": "Тестовый курс", "sections": [100], "update_date": "2024-01-01T00:00:00Z",
                 "cover": "https://stepik.org/media/cover.png", "summary": "<p>Кратко</p>", "progress": "78-10",
                 "authors": [5], "lessons_count": 2, "videos_duration": 75, "language": "ru"},
        }
        self.sections = {100: {"id": 100, "title": "Модуль", "position": 1, "units": [1000, 1001], "course": 10}}
        self.units = {
            1000: {"id": 1000, "lesson": 500, "section": 100, "position": 1},
            1001: {"id": 1001, "lesson": 501, "section": 100, "position": 2},
        }
        self.lessons = {
            500: {"id": 500, "title": "Урок 1", "steps": [5000, 5001], "update_date": "2024-01-01T00:00:00Z"},
            501: {"id": 501, "title": "Урок 2", "steps": [5002], "update_date": "2024-01-01T00:00:00Z"},
        }
        self.steps = {
            5000: {"id": 5000, "lesson": 500, "position": 1, "update_date": "2024-01-01T00:00:00Z", "status": "ready", "progress": "77-5000",
                   "block": {"name": "text", "text": '<p>Теория <img src="/media/pic.png"> <span class="math-tex">\\(x^2\\)</span></p>'
                             '<a href="/media/attachments/lesson/500/data.csv">data</a> <a href="https://example.com/page">внешняя</a>'
                             '<script>alert(1)</script>', "options": {}, "video": None}},
            5001: {"id": 5001, "lesson": 500, "position": 2, "update_date": "2024-01-01T00:00:00Z", "status": "ready", "progress": "77-5001",
                   "block": {"name": "code", "text": "<p>Сложите числа</p>",
                             "options": {"samples": [["1 2", "3"]], "code_templates": {"python3": "a, b = ..."}, "execution_time_limit": 5}}},
            5002: {"id": 5002, "lesson": 501, "position": 1, "update_date": "2024-01-01T00:00:00Z", "status": "ready", "progress": "77-5002",
                   "block": {"name": "puzzle-xyz", "text": "<p>Неизвестный тип</p>", "options": {"k": 1}}},
        }
        self.progresses = {
            "78-10": {"id": "78-10", "n_steps": 3, "n_steps_passed": 1, "score": 1.0, "cost": 3, "n_steps_attempted": 1, "is_passed": False},
            "77-5000": {"id": "77-5000", "is_passed": True, "score": 0, "cost": 0, "n_steps_passed": 1, "n_steps_attempted": 1, "last_viewed": 1},
        }
        self.users = {5: {"id": 5, "full_name": "Иван Автор"}}
        self.files: dict[str, bytes] = {
            "https://stepik.org/media/pic.png": b"PNGDATA",
            "https://stepik.org/media/cover.png": b"COVER",
            "https://stepik.org/media/attachments/lesson/500/data.csv": b"a,b\n1,2\n",
        }
        self.denied_files: set[str] = set()
        self.truncate_once: dict[str, int] = {}  # url → bytes to send before "connection drop"
        self.denied_lessons: set[int] = set()

    def add_video_step(self) -> None:
        """Turn step 5002 into a video step with two qualities and a thumbnail."""
        self.steps[5002]["block"] = {
            "name": "video", "text": "", "subtitle_files": [{"language": "ru", "url": "https://stepik.org/media/subtitles/42_ru.srt"}],
            "video": {"id": 42, "duration": 75, "thumbnail": "https://cdn.stepik.net/t.jpg",
                      "urls": [{"quality": "1080", "url": "https://cdn.stepik.net/v/1080.mp4"},
                               {"quality": "720", "url": "https://cdn.stepik.net/v/720.mp4"},
                               {"quality": "360", "url": "https://cdn.stepik.net/v/360.mp4"}]},
        }
        self.files["https://cdn.stepik.net/v/1080.mp4"] = b"V1080" * 4000
        self.files["https://cdn.stepik.net/v/720.mp4"] = b"V720-" * 3000
        self.files["https://cdn.stepik.net/v/360.mp4"] = b"V360-" * 1000
        self.files["https://cdn.stepik.net/t.jpg"] = b"THUMB"
        self.files["https://stepik.org/media/subtitles/42_ru.srt"] = "1\n00:00:01,500 --> 00:00:03,000\nПривет\n".encode()

    def media_gets(self, calls: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Real downloads: GET requests to file URLs, excluding 1-byte size probes (``Range: bytes=0-0``)."""
        return [c for c in calls if c["method"] == "GET" and c["url"] in self.files and c["headers"].get("Range") != "bytes=0-0"]

    def _file(self, call: dict[str, Any]) -> FakeResponse:
        url = call["url"]
        if url in self.denied_files:
            return FakeResponse(403, {"detail": "forbidden"})
        body = self.files[url]
        headers = {"Content-Type": "application/octet-stream", "ETag": f'"{hash(body)}"'}
        if call["method"] == "HEAD":
            if urlparse(url).hostname == "cdn.stepik.net":  # like the real CDN: HEAD is not allowed
                return FakeResponse(405, body=b"", url=url)
            return FakeResponse(200, body=b"", headers={**headers, "Content-Length": str(len(body))}, url=url)
        rng = call["headers"].get("Range")
        if rng:
            start_s, _, end_s = rng.split("=")[1].partition("-")
            start = int(start_s)
            end = int(end_s) if end_s else len(body) - 1
            if start >= len(body):
                return FakeResponse(416, body=b"", url=url)
            part = body[start : end + 1]
            return FakeResponse(206, body=part, headers={**headers, "Content-Length": str(len(part)), "Content-Range": f"bytes {start}-{start + len(part) - 1}/{len(body)}"}, url=url)
        if url in self.truncate_once:
            cut = self.truncate_once.pop(url)
            return FakeResponse(200, body=body[:cut], headers={**headers, "Content-Length": str(len(body))}, url=url)
        return FakeResponse(200, body=body, headers={**headers, "Content-Length": str(len(body))}, url=url)

    def handle(self, call: dict[str, Any]) -> FakeResponse:
        url = call["url"]
        if url in self.files:
            return self._file(call)
        path = urlparse(url).path.removeprefix("/api/").strip("/")
        q = call["query"]
        raw_ids = [v for k, v in q if k == "ids[]"]
        meta = {"page": 1, "has_next": False, "has_previous": False}
        if path == "stepics/1":
            return FakeResponse(200, {"profiles": [{"id": 77, "is_guest": False}]})
        if path in ("attachments", "submissions", "attempts"):
            return FakeResponse(200, {"meta": meta, path: []})
        if path == "user-courses":
            return FakeResponse(200, {"meta": meta, "user-courses": [{"course": 10, "is_archived": False}]})
        if path == "progresses":
            return FakeResponse(200, {"meta": meta, "progresses": [self.progresses[i] for i in raw_ids if i in self.progresses]})
        if path == "users":
            return FakeResponse(200, {"meta": meta, "users": [self.users[int(i)] for i in raw_ids if int(i) in self.users]})
        tables = {"courses": self.courses, "sections": self.sections, "units": self.units, "lessons": self.lessons, "steps": self.steps}
        name, _, obj_id = path.partition("/")
        if name in tables:
            ids = [int(obj_id)] if obj_id else [int(i) for i in raw_ids]
            if name == "courses" and dict(q).get("teacher"):
                return FakeResponse(200, {"meta": meta, "courses": []})
            if name == "steps" and any(self.steps[i]["lesson"] in self.denied_lessons for i in ids if i in self.steps):
                return FakeResponse(403, {"detail": "forbidden"})
            return FakeResponse(200, {"meta": meta, name: [tables[name][i] for i in ids if i in tables[name]]})
        return FakeResponse(404, {"detail": "not found"})


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return replace(
        Settings(),
        client_id="cid",
        client_secret="secret",
        backup_dir=tmp_path / "courses",
        token_file=tmp_path / ".secrets" / "token.json",
        log_dir=tmp_path / "logs",
        data_dir=tmp_path / "data",
        catalog_dir=tmp_path,
        max_retries=2,
        requests_per_second=0,
        download_workers=2,
        min_free_space_mb=0,
    )


@pytest.fixture
def fake_stepik() -> FakeStepik:
    return FakeStepik()
