"""Shared state and helpers of the site (archive, database, templates, navigation)."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from fastapi import HTTPException, Request
from fastapi.templating import Jinja2Templates

from config import Settings
from web.archive import Archive, CourseData, LessonEntry
from web.store import Store

WEB_DIR = Path(__file__).resolve().parent


@dataclass
class SiteContext:
    """Everything request handlers need."""

    settings: Settings
    archive: Archive
    store: Store
    templates: Jinja2Templates

    def course(self, course_id: int) -> CourseData:
        """Course from the local archive or 404."""
        course = self.archive.get(course_id)
        if not course:
            raise HTTPException(404, "Курс не найден в локальном архиве")
        return course

    def lesson(self, course: CourseData, lesson_id: int) -> LessonEntry:
        """Downloaded lesson or 404."""
        lesson = course.lesson(lesson_id)
        if not lesson or not lesson.dir:
            raise HTTPException(404, "Урок не найден в локальном архиве")
        return lesson

    def progress(self, course: CourseData) -> dict[str, Any]:
        """Done = marked locally or passed on Stepik."""
        done = self.store.done_steps(course.id) | course.stepik_passed()
        all_ids = {sid for lesson in course.lessons for sid in lesson.step_ids}
        total = course.total_steps
        n = len(done & all_ids)
        return {"done": n, "total": total, "pct": round(100 * n / total) if total else 0, "ids": done}

    def toc(self, course: CourseData, done: set[int]) -> list[dict[str, Any]]:
        """Modules with lessons and per-lesson progress."""
        sections: list[dict[str, Any]] = []
        for lesson in course.lessons:
            if not sections or sections[-1]["title"] != lesson.section_title:
                sections.append({"title": lesson.section_title, "position": lesson.section_position, "lessons": []})
            n_done = sum(1 for sid in lesson.step_ids if sid in done)
            sections[-1]["lessons"].append({"lesson": lesson, "done": n_done, "total": len(lesson.step_ids), "available": lesson.dir is not None})
        return sections

    def continue_url(self, course: CourseData) -> str | None:
        """Last position, else first unfinished step, else the first step."""
        pos = self.store.get_position(course.id)
        if pos and course.lesson(pos[0]):
            return f"/course/{course.id}/lesson/{pos[0]}/step/{pos[1]}"
        done = self.progress(course)["ids"]
        for lesson in course.lessons:
            for i, sid in enumerate(lesson.step_ids, 1):
                if sid not in done and lesson.dir:
                    return f"/course/{course.id}/lesson/{lesson.id}/step/{i}"
        first = next((lesson for lesson in course.lessons if lesson.dir), None)
        return f"/course/{course.id}/lesson/{first.id}/step/1" if first else None

    def neighbours(self, course: CourseData, lesson: LessonEntry, pos: int, n_steps: int) -> tuple[str | None, str | None]:
        """Previous / next step URLs across lesson boundaries."""
        idx = course.lessons.index(lesson)
        prev_lesson = next((x for x in reversed(course.lessons[:idx]) if x.dir), None)
        next_lesson = next((x for x in course.lessons[idx + 1 :] if x.dir), None)
        base = f"/course/{course.id}/lesson"
        if pos > 1:
            prev_url: str | None = f"{base}/{lesson.id}/step/{pos - 1}"
        else:
            prev_url = f"{base}/{prev_lesson.id}/step/{len(prev_lesson.step_ids) or 1}" if prev_lesson else None
        if pos < n_steps:
            next_url: str | None = f"{base}/{lesson.id}/step/{pos + 1}"
        else:
            next_url = f"{base}/{next_lesson.id}/step/1" if next_lesson else None
        return prev_url, next_url


def ctx(request: Request) -> SiteContext:
    """The site context stored on the application."""
    context: SiteContext = request.app.state.ctx
    return context
