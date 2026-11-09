"""Checks how much of each course is actually accessible (read-only probes)."""

from __future__ import annotations

import logging
from dataclasses import asdict, dataclass
from typing import Any

from api_client import ApiError, ForbiddenError, StepikClient

logger = logging.getLogger(__name__)

STATUS_OK = "доступен"
STATUS_PARTIAL = "частично"
STATUS_NONE = "недоступен"
STATUS_ORDER = {STATUS_OK: 0, STATUS_PARTIAL: 1, STATUS_NONE: 2}
STATUS_ICON = {STATUS_OK: "✅", STATUS_PARTIAL: "🟡", STATUS_NONE: "❌"}


@dataclass
class CourseAccess:
    """Access check result for one course."""

    status: str = STATUS_NONE
    sections: int = 0
    lessons_total: int = 0
    lessons_available: int = 0
    content_ok: bool = False
    content_locked: bool = False
    note: str = ""

    def to_dict(self) -> dict[str, Any]:
        """Serializable form."""
        return asdict(self)


class AccessService:
    """Determines course accessibility: visible lessons + content probes of first/middle/last lessons."""

    def __init__(self, client: StepikClient) -> None:
        self.client = client

    def check_course(self, course: dict[str, Any]) -> CourseAccess:
        """Probe one course (≈4 batched requests)."""
        row = CourseAccess(sections=len(course.get("sections") or []))
        is_paid = bool(course.get("is_paid"))
        try:
            sections = self.client.get_by_ids("sections", course.get("sections") or [])
            units = self.client.get_by_ids("units", [u for s in sections for u in (s.get("units") or [])])
            lesson_ids = [u["lesson"] for u in units if u.get("lesson")]
            row.lessons_total = len(lesson_ids)
            lessons = self.client.get_by_ids("lessons", lesson_ids)
            row.lessons_available = len(lessons)
            with_steps = [lesson for lesson in lessons if lesson.get("steps")]
            # Paid courses often open only the first lessons: probe first, middle and last.
            probes = {id(x): x for x in (with_steps[:1] + with_steps[len(with_steps) // 2 : len(with_steps) // 2 + 1] + with_steps[-1:])}
            step_ids = [lesson["steps"][-1] for lesson in probes.values()]
            if step_ids:
                steps = self.client.get_by_ids("steps", step_ids)
                open_steps = sum(1 for s in steps if s.get("block"))
                row.content_ok = open_steps > 0
                row.content_locked = open_steps < len(step_ids)
        except ForbiddenError:
            row.note = "403 — нет доступа"
        except ApiError as exc:
            row.note = f"ошибка API: {exc}"
            logger.warning("Проверка курса %s: %s", course["id"], exc)

        if not course.get("sections"):
            row.note = row.note or "в курсе нет модулей (не опубликован или закрыт)"
        elif row.content_ok and not row.content_locked and row.lessons_total and row.lessons_available == row.lessons_total:
            row.status = STATUS_OK
        elif row.content_ok and row.lessons_available:
            row.status = STATUS_PARTIAL
            notes = []
            if row.lessons_available < row.lessons_total:
                notes.append(f"недоступно уроков: {row.lessons_total - row.lessons_available}")
            if row.content_locked:
                notes.append("часть шагов закрыта" + (" (платный контент)" if is_paid else ""))
            row.note = row.note or "; ".join(notes)
        else:
            row.note = row.note or ("платный контент не куплен" if is_paid else "содержимое шагов не выдаётся")
        return row
