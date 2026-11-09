"""Pydantic models of the site's JSON API (/api/...)."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field


class ProgressIn(BaseModel):
    """Mark a step done/undone."""

    course_id: int
    lesson_id: int
    step_id: int
    done: bool


class NoteIn(BaseModel):
    """Personal note / own answer for a step."""

    course_id: int
    step_id: int
    text: str = Field(max_length=100_000)


class VideoIn(BaseModel):
    """Video playback position."""

    step_id: int
    seconds: float = Field(ge=0)


class OkOut(BaseModel):
    """Generic acknowledgement."""

    ok: bool = True


class ProgressOut(OkOut):
    """Course progress after a change."""

    done: int
    total: int
    pct: int


class CourseOut(BaseModel):
    """Course card."""

    id: int
    title: str
    lessons: int
    steps: int
    done: int
    pct: int
    cover: str | None = None
    url: str


class LessonOut(BaseModel):
    """Lesson in a course table of contents."""

    id: int
    title: str
    index: int
    steps: int
    done: int
    available: bool


class SectionOut(BaseModel):
    """Module with its lessons."""

    title: str
    position: int
    lessons: list[LessonOut]


class CourseDetailOut(CourseOut):
    """Course with table of contents and the last position."""

    sections: list[SectionOut]
    continue_url: str


class StepBriefOut(BaseModel):
    """Step in a lesson's step list."""

    id: int
    position: int
    type: str
    label: str
    done: bool
    stepik_passed: bool
    has_note: bool


class LessonDetailOut(BaseModel):
    """Lesson with its steps."""

    id: int
    title: str
    course_id: int
    section: str
    steps: list[StepBriefOut]


class StepDetailOut(BaseModel):
    """Full step: sanitized HTML and task parts."""

    id: int
    position: int
    type: str
    label: str
    locked: bool
    html: str
    stepik_url: str
    video: dict[str, Any] | None = None
    code: dict[str, Any] | None = None
    choice: dict[str, Any] | None = None
    pairs: list[dict[str, str]] | None = None
    sorting: list[str] | None = None
    notebooks: list[dict[str, str]] = []
    submissions: list[dict[str, Any]] = []
    done: bool
    stepik_passed: bool
    note: str
    video_position: float


class SearchHitOut(BaseModel):
    """Full-text search result."""

    course_id: int
    lesson_id: int
    position: int
    step_id: int
    lesson_title: str
    course_title: str
    snippet: str
    url: str
