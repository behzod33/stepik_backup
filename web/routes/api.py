"""JSON API (/api/...): courses, lessons, steps, search, progress, notes."""

from __future__ import annotations

import html

from fastapi import APIRouter, HTTPException, Request

from web.context import ctx
from web.render import step_view
from web.schemas import (
    CourseDetailOut,
    CourseOut,
    LessonDetailOut,
    LessonOut,
    NoteIn,
    OkOut,
    ProgressIn,
    ProgressOut,
    SearchHitOut,
    SectionOut,
    StepBriefOut,
    StepDetailOut,
    VideoIn,
)

router = APIRouter(prefix="/api", tags=["api"])
TYPE_LABELS = {"text": "Теория", "video": "Видео", "code": "Код", "choice": "Тест"}


def _course_out(request: Request, course_id: int) -> CourseOut:
    c = ctx(request)
    course = c.course(course_id)
    prog = c.progress(course)
    return CourseOut(
        id=course.id, title=course.title, lessons=len(course.lessons), steps=prog["total"], done=prog["done"], pct=prog["pct"],
        cover=course.media_url(course.course.get("cover")), url=f"/course/{course.id}",
    )


@router.get("/courses", response_model=list[CourseOut])
def list_courses(request: Request) -> list[CourseOut]:
    """Downloaded courses with progress."""
    return [_course_out(request, course.id) for course in ctx(request).archive.courses()]


@router.get("/courses/{course_id}", response_model=CourseDetailOut)
def get_course(request: Request, course_id: int) -> CourseDetailOut:
    """Course with its table of contents."""
    c = ctx(request)
    course = c.course(course_id)
    base = _course_out(request, course_id)
    sections = [
        SectionOut(
            title=s["title"], position=s["position"],
            lessons=[LessonOut(id=x["lesson"].id, title=x["lesson"].title, index=x["lesson"].index, steps=x["total"], done=x["done"], available=x["available"]) for x in s["lessons"]],
        )
        for s in c.toc(course, c.progress(course)["ids"])
    ]
    return CourseDetailOut(**base.model_dump(), sections=sections, continue_url=c.continue_url(course) or base.url)


@router.get("/courses/{course_id}/lessons/{lesson_id}", response_model=LessonDetailOut)
def get_lesson(request: Request, course_id: int, lesson_id: int) -> LessonDetailOut:
    """Lesson with its step list and marks."""
    c = ctx(request)
    course = c.course(course_id)
    lesson = c.lesson(course, lesson_id)
    done, passed, noted = c.progress(course)["ids"], course.stepik_passed(), c.store.noted_steps(course_id)
    steps = []
    for i, s in enumerate(c.archive.load_steps(lesson), 1):
        name = (s.get("block") or {}).get("name") or ""
        steps.append(StepBriefOut(id=s["id"], position=i, type=name, label=TYPE_LABELS.get(name, name or "—"), done=s["id"] in done, stepik_passed=s["id"] in passed, has_note=s["id"] in noted))
    return LessonDetailOut(id=lesson.id, title=lesson.title, course_id=course_id, section=lesson.section_title, steps=steps)


@router.get("/courses/{course_id}/lessons/{lesson_id}/steps/{pos}", response_model=StepDetailOut)
def get_step(request: Request, course_id: int, lesson_id: int, pos: int) -> StepDetailOut:
    """One step: sanitized HTML, task parts, own progress and note."""
    c = ctx(request)
    course = c.course(course_id)
    steps = c.archive.load_steps(c.lesson(course, lesson_id))
    if not 1 <= pos <= len(steps):
        raise HTTPException(404, "Шаг не найден")
    step = steps[pos - 1]
    view = step_view(step, course, c.settings.base_url)
    return StepDetailOut(
        id=step["id"], position=pos, type=view["type"], label=view["label"], locked=view["locked"], html=view["html"],
        stepik_url=view["stepik_url"], video=view.get("video"), code=view.get("code"), choice=view.get("choice"),
        pairs=view.get("pairs"), sorting=view.get("sorting"), notebooks=view.get("notebooks") or [], submissions=view.get("submissions") or [],
        done=step["id"] in c.progress(course)["ids"], stepik_passed=step["id"] in course.stepik_passed(),
        note=c.store.get_note(step["id"]), video_position=c.store.get_video_position(step["id"]),
    )


@router.get("/search", response_model=list[SearchHitOut])
def api_search(request: Request, q: str) -> list[SearchHitOut]:
    """Full-text search over downloaded steps."""
    return [
        SearchHitOut(
            course_id=r["course_id"], lesson_id=r["lesson_id"], position=r["position"], step_id=r["step_id"],
            lesson_title=r["lesson_title"], course_title=r["course_title"],
            snippet=html.escape(r["snip"]).replace("[[", "<mark>").replace("]]", "</mark>"),
            url=f"/course/{r['course_id']}/lesson/{r['lesson_id']}/step/{r['position']}",
        )
        for r in ctx(request).store.search(q)
    ]


@router.post("/progress", response_model=ProgressOut)
def api_progress(request: Request, data: ProgressIn) -> ProgressOut:
    """Mark a step done / not done."""
    c = ctx(request)
    course = c.course(data.course_id)
    c.store.set_done(data.course_id, data.lesson_id, data.step_id, data.done)
    prog = c.progress(course)
    return ProgressOut(done=prog["done"], total=prog["total"], pct=prog["pct"])


@router.post("/note", response_model=OkOut)
def api_note(request: Request, data: NoteIn) -> OkOut:
    """Save a personal note / own answer."""
    ctx(request).store.set_note(data.course_id, data.step_id, data.text)
    return OkOut()


@router.post("/video", response_model=OkOut)
def api_video(request: Request, data: VideoIn) -> OkOut:
    """Remember the playback position."""
    ctx(request).store.set_video_position(data.step_id, data.seconds)
    return OkOut()
