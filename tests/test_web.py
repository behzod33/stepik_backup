"""Local site: pages, media with Range, progress/notes API, sanitization, search."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from api_client import StepikClient
from backup_manager import BackupManager, BackupOptions
from tests.conftest import FakeSession
from web.app import create_app
from web.render import sanitize


@pytest.fixture
def site(settings, fake_stepik):
    fake_stepik.add_video_step()
    client = StepikClient(settings, token_provider=lambda f: "T", session=FakeSession(fake_stepik.handle), sleep=lambda s: None)
    BackupManager(settings, client).backup_course(10, BackupOptions())
    return TestClient(create_app(settings))


H = {"X-Requested-With": "fetch"}


def test_index_and_course_pages(site):
    r = site.get("/")
    assert r.status_code == 200 and "Тестовый курс" in r.text and "/media/10/images/" in r.text
    r = site.get("/course/10")
    assert r.status_code == 200 and "Урок 1" in r.text and "Урок 2" in r.text
    assert "default-src 'self'" in r.headers["content-security-policy"]


def test_step_page_renders_sanitized_content(site):
    r = site.get("/course/10/lesson/500/step/1")
    assert r.status_code == 200
    assert "alert(1)" not in r.text
    assert 'src="/media/10/images/' in r.text
    assert 'class="math-tex"' in r.text
    assert 'data-next="/course/10/lesson/500/step/2"' in r.text
    assert "https://stepik.org/lesson/500/step/1" in r.text
    code = site.get("/course/10/lesson/500/step/2").text
    assert "a, b = ..." in code and "language-python" in code


def test_video_step_and_range(site):
    r = site.get("/course/10/lesson/501/step/1")
    assert '<video id="player"' in r.text and 'src="/media/10/videos/5002_720.mp4"' in r.text
    full = site.get("/media/10/videos/5002_720.mp4")
    assert full.status_code == 200 and len(full.content) == 15000
    part = site.get("/media/10/videos/5002_720.mp4", headers={"Range": "bytes=100-199"})
    assert part.status_code == 206 and len(part.content) == 100 and part.headers["content-range"] == "bytes 100-199/15000"


def test_media_path_traversal_blocked(site):
    assert site.get("/media/10/manifest.json").status_code == 404
    assert site.get("/media/10/%2e%2e/%2e%2e/secret").status_code == 404
    assert site.get("/media/10/..%2F..%2Fconftest.py").status_code == 404


def test_progress_notes_and_continue(site):
    body = {"course_id": 10, "lesson_id": 500, "step_id": 5001, "done": True}
    assert site.post("/api/progress", json=body).status_code == 403  # no fetch header → rejected
    r = site.post("/api/progress", json=body, headers=H)
    assert r.json()["done"] == 2  # 5000 passed on Stepik + 5001 marked locally
    assert site.post("/api/note", json={"course_id": 10, "step_id": 5001, "text": "мой ответ 3"}, headers=H).json()["ok"]
    page = site.get("/course/10/lesson/500/step/2").text
    assert "мой ответ 3" in page and 'id="done" checked' in page
    assert site.post("/api/video", json={"step_id": 5002, "seconds": 33.5}, headers=H).json()["ok"]
    assert 'data-start="33.5"' in site.get("/course/10/lesson/501/step/1").text
    r = site.get("/course/10/continue", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/course/10/lesson/501/step/1"


def test_search(site):
    r = site.get("/search", params={"q": "сложите"})
    assert r.status_code == 200 and "<mark>" in r.text and "/course/10/lesson/500/step/2" in r.text
    assert "найдено: 0" in site.get("/search", params={"q": "несуществующееслово"}).text


def test_sanitize_strips_dangerous_markup():
    course = type("C", (), {"media_url": lambda self, k: None})()
    html = '<p onclick="x()">t</p><img src="javascript:alert(1)"><iframe src="https://youtube.com/embed/1"></iframe><a href="/x">l</a>'
    out = sanitize(html, course)
    assert "onclick" not in out and "javascript:" not in out and "<iframe" not in out
    assert "https://youtube.com/embed/1" in out and 'href="https://stepik.org/x"' in out
