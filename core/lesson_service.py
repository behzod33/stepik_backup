"""Lesson content: steps, attachments and (optionally) the user's own submissions."""

from __future__ import annotations

import logging
from typing import Any

from api_client import ApiError, StepikClient

logger = logging.getLogger(__name__)

# Only the most recent submissions/attempts are kept per step to limit API load.
MAX_SUBMISSIONS_PER_STEP = 20


class LessonService:
    """Read-only access to lesson-level objects."""

    def __init__(self, client: StepikClient) -> None:
        self.client = client

    def get_steps(self, lesson: dict[str, Any]) -> list[dict[str, Any]]:
        """Steps of a lesson ordered by position."""
        steps = self.client.get_by_ids("steps", lesson.get("steps") or [])
        steps.sort(key=lambda s: (s.get("position") or 0, s["id"]))
        return steps

    def get_steps_bulk(self, step_ids: list[int]) -> dict[int, dict[str, Any]]:
        """All steps of a course in a few batched requests, keyed by id."""
        return {int(s["id"]): s for s in self.client.get_by_ids("steps", step_ids)}

    def get_attachments(self, *, lesson_id: int | None = None, course_id: int | None = None) -> list[dict[str, Any]]:
        """Attachments of a lesson or a course (``/api/attachments``)."""
        params: dict[str, Any] = {}
        if lesson_id is not None:
            params["lesson"] = lesson_id
        if course_id is not None:
            params["course"] = course_id
        try:
            return list(self.client.paginate("attachments", params))
        except ApiError as exc:
            logger.info("Вложения недоступны (%s): %s", params, exc)
            return []

    def _first_page(self, resource: str, params: dict[str, Any]) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        for item in self.client.paginate(resource, params):
            items.append(item)
            if len(items) >= MAX_SUBMISSIONS_PER_STEP:
                break
        return items

    def get_my_submissions(self, step_id: int, user_id: int) -> list[dict[str, Any]]:
        """The user's own submissions for a step, newest first (read-only)."""
        return self._first_page("submissions", {"step": step_id, "user": user_id, "order": "desc"})

    def get_my_attempts(self, step_id: int, user_id: int) -> list[dict[str, Any]]:
        """The user's existing attempts for a step (contain the task dataset). Never creates attempts."""
        return self._first_page("attempts", {"step": step_id, "user": user_id})
