"""Local learning site (FastAPI + Jinja2). Reads only the local archive; works fully offline."""

from __future__ import annotations

import html
import logging
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel

from config import Settings
from utils import read_json
from web.archive import Archive, CourseData
from web.render import step_view
from web.store import Store

logger = logging.getLogger(__name__)
WEB_DIR = Path(__file__).resolve().parent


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
    text: str


class VideoIn(BaseModel):
    """Video playback position."""

    step_id: int
    seconds: float


def _course_progress(course: CourseData, store: Store) -> dict[str, Any]:
    done = store.done_steps(course.id) | course.stepik_passed()
    total = course.total_steps
    all_ids = {sid for lesson in course.lessons for sid in lesson.step_ids}
    n = len(done & all_ids)
    return {"done": n, "total": total, "pct": round(100 * n / total) if total else 0, "ids": done}


def create_app(settings: Settings) -> FastAPI:
    """Application factory."""
    app = FastAPI(title="Stepik — локальный архив", docs_url=None, redoc_url=None, openapi_url=None)
    archive = Archive(settings.backup_dir)
    store = Store(settings.data_dir / "learning.db")
    try:
        store.update_index(settings.backup_dir)
    except Exception as exc:  # noqa: BLE001 - search index is optional at startup
        logger.warning("Индекс поиска не обновлён: %s", exc)
    templates = Jinja2Templates(directory=str(WEB_DIR / "templates"))
    app.mount("/static", StaticFiles(directory=str(WEB_DIR / "static")), name="static")
    app.state.archive, app.state.store = archive, store

    def get_course(course_id: int) -> CourseData:
        course = archive.get(course_id)
        if not course:
            raise HTTPException(404, "Курс не найден в локальном архиве")
        return course

    @app.middleware("http")
    async def security_headers(request: Request, call_next):
        if request.method == "POST" and request.headers.get("x-requested-with") != "fetch":
            return JSONResponse({"detail": "forbidden"}, status_code=403)  # blocks cross-site form posts
        response = await call_next(request)
        response.headers.setdefault(
            "Content-Security-Policy",
            "default-src 'self'; img-src 'self' data: https: http:; media-src 'self'; style-src 'self' 'unsafe-inline'; "
            "script-src 'self'; font-src 'self' data:; object-src 'none'; frame-src 'none'; base-uri 'none'",
        )
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("Referrer-Policy", "no-referrer")
        return response

    @app.get("/", response_class=HTMLResponse)
    def index(request: Request) -> HTMLResponse:
        cards = []
        for course in archive.courses():
            prog = _course_progress(course, store)
            cards.append({"course": course, "progress": prog, "cover": course.media_url(course.course.get("cover")), "has_position": store.get_position(course.id) is not None})
        catalog = read_json(settings.catalog_dir / "catalog.json", default=None)
        return templates.TemplateResponse(request, "index.html", {"cards": cards, "catalog": catalog})

    @app.get("/catalog", response_class=HTMLResponse)
    def catalog(request: Request) -> HTMLResponse:
        data = read_json(settings.catalog_dir / "catalog.json", default=None) or {}
        local_ids = {c.id for c in archive.courses()}
        return templates.TemplateResponse(request, "catalog.html", {"data": data, "local_ids": local_ids})

    @app.get("/course/{course_id}", response_class=HTMLResponse)
    def course_page(request: Request, course_id: int) -> HTMLResponse:
        course = get_course(course_id)
        prog = _course_progress(course, store)
        sections: list[dict[str, Any]] = []
        for lesson in course.lessons:
            if not sections or sections[-1]["title"] != lesson.section_title:
                sections.append({"title": lesson.section_title, "position": lesson.section_position, "lessons": []})
            n_done = sum(1 for sid in lesson.step_ids if sid in prog["ids"])
            sections[-1]["lessons"].append({"lesson": lesson, "done": n_done, "total": len(lesson.step_ids), "available": lesson.dir is not None})
        return templates.TemplateResponse(
            request,
            "course.html",
            {"course": course, "sections": sections, "progress": prog, "position": store.get_position(course_id), "cover": course.media_url(course.course.get("cover"))},
        )

    @app.get("/course/{course_id}/continue")
    def continue_course(course_id: int) -> RedirectResponse:
        course = get_course(course_id)
        pos = store.get_position(course_id)
        if pos and course.lesson(pos[0]):
            return RedirectResponse(f"/course/{course_id}/lesson/{pos[0]}/step/{pos[1]}", status_code=303)
        done = _course_progress(course, store)["ids"]
        for lesson in course.lessons:  # first lesson with an unfinished step
            for i, sid in enumerate(lesson.step_ids, 1):
                if sid not in done and lesson.dir:
                    return RedirectResponse(f"/course/{course_id}/lesson/{lesson.id}/step/{i}", status_code=303)
        first = next((lesson for lesson in course.lessons if lesson.dir), None)
        if not first:
            raise HTTPException(404, "В архиве нет уроков")
        return RedirectResponse(f"/course/{course_id}/lesson/{first.id}/step/1", status_code=303)

    @app.get("/course/{course_id}/lesson/{lesson_id}", response_class=HTMLResponse)
    def lesson_redirect(course_id: int, lesson_id: int) -> RedirectResponse:
        return RedirectResponse(f"/course/{course_id}/lesson/{lesson_id}/step/1", status_code=303)

    @app.get("/course/{course_id}/lesson/{lesson_id}/step/{pos}", response_class=HTMLResponse)
    def step_page(request: Request, course_id: int, lesson_id: int, pos: int) -> HTMLResponse:
        course = get_course(course_id)
        lesson = course.lesson(lesson_id)
        if not lesson or not lesson.dir:
            raise HTTPException(404, "Урок не найден в локальном архиве")
        steps = archive.load_steps(lesson)
        if not steps:
            raise HTTPException(404, "В уроке нет сохранённых шагов (нужен формат json или both)")
        pos = max(1, min(pos, len(steps)))
        step = steps[pos - 1]
        store.set_position(course_id, lesson_id, pos)
        prog = _course_progress(course, store)
        idx = course.lessons.index(lesson)
        prev_lesson = next((x for x in reversed(course.lessons[:idx]) if x.dir), None)
        next_lesson = next((x for x in course.lessons[idx + 1 :] if x.dir), None)
        prev_url = f"/course/{course_id}/lesson/{lesson_id}/step/{pos - 1}" if pos > 1 else (
            f"/course/{course_id}/lesson/{prev_lesson.id}/step/{len(prev_lesson.step_ids) or 1}" if prev_lesson else None)
        next_url = f"/course/{course_id}/lesson/{lesson_id}/step/{pos + 1}" if pos < len(steps) else (
            f"/course/{course_id}/lesson/{next_lesson.id}/step/1" if next_lesson else None)
        view = step_view(step, course, settings.base_url)
        return templates.TemplateResponse(
            request,
            "step.html",
            {
                "course": course, "lesson": lesson, "steps": steps, "pos": pos, "step": view,
                "done_ids": prog["ids"], "stepik_passed": course.stepik_passed(), "local_done": store.done_steps(course_id),
                "note": store.get_note(step["id"]), "noted": store.noted_steps(course_id),
                "video_pos": store.get_video_position(step["id"]), "prev_url": prev_url, "next_url": next_url,
                "lesson_index": idx + 1, "lesson_count": len(course.lessons),
            },
        )

    @app.get("/search", response_class=HTMLResponse)
    def search(request: Request, q: str = "") -> HTMLResponse:
        results = store.search(q) if q.strip() else []
        for r in results:  # escape first, then turn FTS markers into <mark>
            r["snip_html"] = html.escape(r["snip"]).replace("[[", "<mark>").replace("]]", "</mark>")
        return templates.TemplateResponse(request, "search.html", {"q": q, "results": results})

    @app.api_route("/media/{course_id}/{path:path}", methods=["GET", "HEAD"])
    def media(course_id: int, path: str) -> FileResponse:
        course = get_course(course_id)
        root = course.path.resolve()
        target = (root / path).resolve()
        if root not in target.parents or not target.is_file() or target.suffix in (".part", ".json") or target.name == "manifest.json":
            raise HTTPException(404)
        return FileResponse(target)  # Starlette handles Range → seeking in videos works

    @app.post("/api/progress")
    def api_progress(data: ProgressIn) -> dict[str, Any]:
        store.set_done(data.course_id, data.lesson_id, data.step_id, data.done)
        course = get_course(data.course_id)
        prog = _course_progress(course, store)
        return {"ok": True, "done": prog["done"], "total": prog["total"], "pct": prog["pct"]}

    @app.post("/api/note")
    def api_note(data: NoteIn) -> dict[str, Any]:
        store.set_note(data.course_id, data.step_id, data.text[:100_000])
        return {"ok": True}

    @app.post("/api/video")
    def api_video(data: VideoIn) -> dict[str, Any]:
        store.set_video_position(data.step_id, data.seconds)
        return {"ok": True}

    return app
