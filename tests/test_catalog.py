"""Catalog (COURSES.md / COURSES.html / catalog.json) and access checks."""

from __future__ import annotations

import json

from api_client import StepikClient
from backup_manager import BackupManager, BackupOptions
from core.access_service import STATUS_NONE, STATUS_OK, STATUS_PARTIAL, AccessService
from core.course_service import CourseService
from exporters.catalog import apply_local, build_catalog, refresh_local_catalog, render_html, render_markdown, sort_rows, write_catalog
from tests.conftest import FakeSession


def make(settings, fake):
    return StepikClient(settings, token_provider=lambda f: "T", session=FakeSession(fake.handle), sleep=lambda s: None)


def test_access_statuses(settings, fake_stepik):
    client = make(settings, fake_stepik)
    access = AccessService(client)
    assert access.check_course(fake_stepik.courses[10]).status == STATUS_OK
    fake_stepik.steps[5002]["block"] = None
    fake_stepik.courses[10]["is_paid"] = True
    row = access.check_course(fake_stepik.courses[10])
    assert row.status == STATUS_PARTIAL and "закрыта" in row.note
    fake_stepik.denied_lessons |= {500, 501}
    assert access.check_course(fake_stepik.courses[10]).status == STATUS_NONE


def test_catalog_rows_and_files(settings, fake_stepik):
    client = make(settings, fake_stepik)
    rows = build_catalog(CourseService(client), "all", verbose=False)
    assert len(rows) == 1
    r = rows[0]
    assert r["authors"] == ["Иван Автор"] and r["steps"] == 3 and r["progress"]["pct"] == 33
    assert r["access"]["status"] == STATUS_OK and r["enrolled"]
    apply_local(rows, settings.backup_dir, settings.catalog_dir)
    assert r["backup"]["state"] == "не скачан"

    BackupManager(settings, client).backup_course(10, BackupOptions())
    apply_local(rows, settings.backup_dir, settings.catalog_dir)
    assert r["backup"]["state"] == "скачан" and r["backup"]["readme"].endswith("README.md")
    paths = write_catalog(rows, settings.catalog_dir)
    md = paths["md"].read_text(encoding="utf-8")
    assert "Всего курсов: **1**" in md and "[локально](courses/10_testovyy-kurs/README.md)" in md
    data = json.loads(paths["json"].read_text(encoding="utf-8"))
    assert data["summary"]["downloaded"] == 1
    assert "<table" in paths["html"].read_text(encoding="utf-8")

    fake_stepik.courses[10]["update_date"] = "2030-01-01T00:00:00Z"
    rows2 = apply_local(build_catalog(CourseService(client), "all", check_access=False, verbose=False), settings.backup_dir, settings.catalog_dir)
    assert rows2[0]["backup"]["state"] == "требует синхронизации"


def test_refresh_local_catalog_without_api(settings, fake_stepik):
    client = make(settings, fake_stepik)
    rows = apply_local(build_catalog(CourseService(client), "all", check_access=False, verbose=False), settings.backup_dir, settings.catalog_dir)
    write_catalog(rows, settings.catalog_dir)
    BackupManager(settings, client).backup_course(10, BackupOptions())
    assert refresh_local_catalog(settings.backup_dir, settings.catalog_dir)
    data = json.loads((settings.catalog_dir / "catalog.json").read_text(encoding="utf-8"))
    assert data["courses"][0]["backup"]["state"] == "скачан"


def test_sorting_and_escaping():
    rows = [
        {"id": 3, "title": "Б", "url": "u", "access": {"status": STATUS_NONE}, "progress": {"pct": 10}, "lessons": 5},
        {"id": 1, "title": "А|x", "url": "u", "access": {"status": STATUS_OK}, "progress": {"pct": 90}, "lessons": 9},
        {"id": 2, "title": "В", "url": "u", "access": {"status": STATUS_PARTIAL}, "progress": {"pct": 50}, "lessons": 1},
    ]
    assert [r["id"] for r in sort_rows(rows, "access")] == [1, 2, 3]
    assert [r["id"] for r in sort_rows(rows, "progress", desc=True)] == [1, 2, 3]
    assert [r["id"] for r in sort_rows(rows, "title")] == [1, 3, 2]
    md = render_markdown(rows, "title", False)
    assert r"А\|x" in md
    page = render_html(rows)
    assert "А|x" in page and "aria-sort" in page
