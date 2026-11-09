"""Course discovery and course structure (sections → units → lessons)."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any

from api_client import ApiError, StepikClient

logger = logging.getLogger(__name__)

SCOPES = ("enrolled", "teaching", "all")


@dataclass
class LessonRef:
    """A lesson placed in the course: its unit and section."""

    lesson: dict[str, Any]
    unit: dict[str, Any]
    section: dict[str, Any]
    index: int  # 1-based position across the whole course


@dataclass
class Syllabus:
    """Course structure resolved from the API."""

    course: dict[str, Any]
    sections: list[dict[str, Any]] = field(default_factory=list)
    units: dict[int, dict[str, Any]] = field(default_factory=dict)
    lessons: list[LessonRef] = field(default_factory=list)
    missing_lessons: list[int] = field(default_factory=list)

    def to_json(self) -> dict[str, Any]:
        """Compact syllabus representation for ``syllabus.json``."""
        by_unit = {ref.unit["id"]: ref for ref in self.lessons}
        sections = []
        for section in self.sections:
            units = []
            for unit_id in section.get("units", []):
                ref = by_unit.get(unit_id)
                unit = self.units.get(unit_id, {})
                units.append(
                    {
                        "unit_id": unit_id,
                        "position": unit.get("position"),
                        "lesson_id": unit.get("lesson"),
                        "lesson_title": ref.lesson.get("title") if ref else None,
                        "steps": ref.lesson.get("steps", []) if ref else [],
                        "update_date": ref.lesson.get("update_date") if ref else None,
                        "available": ref is not None,
                    }
                )
            sections.append(
                {
                    "section_id": section["id"],
                    "position": section.get("position"),
                    "title": section.get("title"),
                    "update_date": section.get("update_date"),
                    "units": units,
                }
            )
        return {
            "course_id": self.course["id"],
            "title": self.course.get("title"),
            "update_date": self.course.get("update_date"),
            "sections": sections,
        }


class CourseService:
    """Read-only operations on courses."""

    def __init__(self, client: StepikClient) -> None:
        self.client = client
        self._user: dict[str, Any] | None = None

    def current_user(self) -> dict[str, Any]:
        """Profile of the authorized user (cached)."""
        if self._user is None:
            self._user = self.client.current_user()
        return self._user

    def user_courses(self) -> dict[int, dict[str, Any]]:
        """``/api/user-courses`` records (enrollment, archive/favorite flags) keyed by course id."""
        return {int(uc["course"]): uc for uc in self.client.paginate("user-courses") if uc.get("course")}

    def enrolled_course_ids(self) -> list[int]:
        """Ids of courses the user is enrolled in (``/api/user-courses``)."""
        return list(self.user_courses())

    def teaching_course_ids(self) -> list[int]:
        """Ids of courses where the user is a teacher/author (``/api/courses?teacher=``)."""
        user_id = self.current_user()["id"]
        return [int(c["id"]) for c in self.client.paginate("courses", {"teacher": user_id})]

    def list_courses(self, scope: str = "enrolled") -> list[dict[str, Any]]:
        """Return full course objects for the given scope (enrolled / teaching / all)."""
        if scope not in SCOPES:
            raise ValueError(f"Неизвестная категория {scope!r}, допустимо: {', '.join(SCOPES)}")
        ids: list[int] = []
        if scope in ("enrolled", "all"):
            ids += self.enrolled_course_ids()
        if scope in ("teaching", "all"):
            try:
                ids += self.teaching_course_ids()
            except ApiError as exc:
                logger.warning("Не удалось получить курсы преподавателя: %s", exc)
        return self.client.get_by_ids("courses", ids)

    def get_progresses(self, progress_ids: list[str | None]) -> dict[str, dict[str, Any]]:
        """``/api/progresses`` (course or step progress ids like ``78-125248`` / ``77-3307685``)."""
        ids = [p for p in progress_ids if p]
        if not ids:
            return {}
        try:
            return {p["id"]: p for p in self.client.get_by_ids("progresses", ids)}
        except ApiError as exc:
            logger.info("Прогресс недоступен: %s", exc)
            return {}

    def get_users(self, user_ids: list[int]) -> dict[int, dict[str, Any]]:
        """Public profiles (``/api/users``) — used for author names."""
        if not user_ids:
            return {}
        try:
            return {int(u["id"]): u for u in self.client.get_by_ids("users", user_ids)}
        except ApiError as exc:
            logger.info("Профили авторов недоступны: %s", exc)
            return {}

    def get_course(self, course_id: int) -> dict[str, Any]:
        """Fetch a single course."""
        return self.client.get_one("courses", course_id)

    def get_syllabus(self, course: dict[str, Any]) -> Syllabus:
        """Resolve sections, units and lessons of a course in API order."""
        syllabus = Syllabus(course=course)
        sections = self.client.get_by_ids("sections", course.get("sections") or [])
        sections.sort(key=lambda s: (s.get("position") or 0, s["id"]))
        syllabus.sections = sections

        unit_ids = [u for s in sections for u in (s.get("units") or [])]
        units = self.client.get_by_ids("units", unit_ids)
        syllabus.units = {u["id"]: u for u in units}

        lesson_ids = [u["lesson"] for u in units if u.get("lesson")]
        lessons = {lesson["id"]: lesson for lesson in self.client.get_by_ids("lessons", lesson_ids)}

        index = 0
        for section in sections:
            for unit_id in section.get("units") or []:
                unit = syllabus.units.get(unit_id)
                if not unit or not unit.get("lesson"):
                    continue
                lesson = lessons.get(unit["lesson"])
                if lesson is None:
                    syllabus.missing_lessons.append(unit["lesson"])
                    continue
                index += 1
                syllabus.lessons.append(LessonRef(lesson=lesson, unit=unit, section=section, index=index))
        return syllabus
