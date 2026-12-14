"""План курса без содержимого: backup --plan-only (раздел 13.2 ТЗ)."""

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from api_client import ApiClient
from core.archive_writer import SYLLABUS_NAME, build_course_dir, find_course_dir
from core.course_service import fetch_author_names
from core.explore_service import CourseOutline, fetch_outline
from core.structure_service import build_syllabus
from exporters.markdown import build_plan_readme
from storage.json_storage import save_json_if_changed, save_text_if_changed
from storage.manifest import README_NAME, is_plan_only_dir


@dataclass
class PlanResult:
    """Итог по курсу. outline = None — есть полная копия, план в ней уже сохранён."""

    course_dir: Path
    outline: CourseOutline | None


def save_course_plan(client: ApiClient, course_id: int, courses_dir: Path, is_dry_run: bool) -> PlanResult:
    """Сохраняет syllabus.json и README.md курса; папку с копией курса не меняет.

    course.json и manifest.json не создаются: по ним сайт, sync и каталог узнают скачанный курс.
    """
    existing = find_course_dir(courses_dir, course_id)
    is_copy = existing is not None and any(existing.iterdir()) and not is_plan_only_dir(existing)
    if existing is not None and is_copy:
        return PlanResult(existing, None)
    outline = fetch_outline(client, course_id)
    course = outline.structure.course
    course_dir = build_course_dir(courses_dir, course)
    if not is_dry_run:
        authors = fetch_author_names(client, list(course.get('authors') or []))
        syllabus = build_plan_syllabus(outline)
        readme = build_plan_readme(course, syllabus, list(authors.values()), outline.structure.missing_lesson_ids)
        save_json_if_changed(course_dir / SYLLABUS_NAME, syllabus)
        save_text_if_changed(course_dir / README_NAME, readme)
    return PlanResult(course_dir, outline)


def build_plan_syllabus(outline: CourseOutline) -> dict[str, Any]:
    """syllabus.json без шагов; is_open — открыт ли урок."""
    syllabus = build_syllabus(outline.structure, {})
    open_ids = {entry.lesson.get('id') for entry in outline.open_lessons}
    for section in syllabus['sections']:
        for lesson in section['lessons']:
            lesson['is_open'] = lesson['lesson_id'] in open_ids
    return syllabus
