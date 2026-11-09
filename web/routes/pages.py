"""HTML pages (Jinja2, rendered on the server)."""

from __future__ import annotations

import html
import re
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, PlainTextResponse, RedirectResponse, Response

from utils import read_json
from web.context import ctx
from web.notebook import render_notebook
from web.render import step_view

router = APIRouter()
_SRT_TIME = re.compile(r"(\d{2}:\d{2}:\d{2}),(\d{3})")


@router.get("/", response_class=HTMLResponse)
def index(request: Request) -> Response:
    """Cards of downloaded courses."""
    c = ctx(request)
    cards = []
    for course in c.archive.courses():
        cards.append(
            {"course": course, "progress": c.progress(course), "cover": course.media_url(course.course.get("cover")),
             "has_position": c.store.get_position(course.id) is not None}
        )
    catalog = read_json(c.settings.catalog_dir / "catalog.json", default=None)
    return c.templates.TemplateResponse(request, "index.html", {"cards": cards, "catalog": catalog})


@router.get("/catalog", response_class=HTMLResponse)
def catalog(request: Request) -> Response:
    """All available courses (from catalog.json), sortable."""
    c = ctx(request)
    data = read_json(c.settings.catalog_dir / "catalog.json", default=None) or {}
    return c.templates.TemplateResponse(request, "catalog.html", {"data": data, "local_ids": {x.id for x in c.archive.courses()}})


@router.get("/course/{course_id}", response_class=HTMLResponse)
def course_page(request: Request, course_id: int) -> Response:
    """Table of contents with progress."""
    c = ctx(request)
    course = c.course(course_id)
    prog = c.progress(course)
    return c.templates.TemplateResponse(
        request,
        "course.html",
        {"course": course, "sections": c.toc(course, prog["ids"]), "progress": prog,
         "position": c.store.get_position(course_id), "cover": course.media_url(course.course.get("cover"))},
    )


@router.get("/course/{course_id}/continue")
def continue_course(request: Request, course_id: int) -> RedirectResponse:
    """Resume where the learner stopped."""
    c = ctx(request)
    url = c.continue_url(c.course(course_id))
    if not url:
        raise HTTPException(404, "В архиве нет уроков")
    return RedirectResponse(url, status_code=303)


@router.get("/course/{course_id}/lesson/{lesson_id}")
def lesson_redirect(course_id: int, lesson_id: int) -> RedirectResponse:
    """First step of a lesson."""
    return RedirectResponse(f"/course/{course_id}/lesson/{lesson_id}/step/1", status_code=303)


@router.get("/course/{course_id}/lesson/{lesson_id}/step/{pos}", response_class=HTMLResponse)
def step_page(request: Request, course_id: int, lesson_id: int, pos: int) -> Response:
    """A step with sidebar, navigation, progress and notes."""
    c = ctx(request)
    course = c.course(course_id)
    lesson = c.lesson(course, lesson_id)
    steps = c.archive.load_steps(lesson)
    if not steps:
        raise HTTPException(404, "В уроке нет сохранённых шагов (нужен формат json или both)")
    pos = max(1, min(pos, len(steps)))
    step = steps[pos - 1]
    c.store.set_position(course_id, lesson_id, pos)
    prev_url, next_url = c.neighbours(course, lesson, pos, len(steps))
    context: dict[str, Any] = {
        "course": course, "lesson": lesson, "steps": steps, "pos": pos, "step": step_view(step, course, c.settings.base_url),
        "done_ids": c.progress(course)["ids"], "stepik_passed": course.stepik_passed(), "local_done": c.store.done_steps(course_id),
        "note": c.store.get_note(step["id"]), "noted": c.store.noted_steps(course_id),
        "video_pos": c.store.get_video_position(step["id"]), "prev_url": prev_url, "next_url": next_url,
        "lesson_index": course.lessons.index(lesson) + 1, "lesson_count": len(course.lessons),
    }
    return c.templates.TemplateResponse(request, "step.html", context)


@router.get("/course/{course_id}/notebook/{path:path}", response_class=HTMLResponse)
def notebook_page(request: Request, course_id: int, path: str) -> Response:
    """Read-only Jupyter notebook view (code is never executed)."""
    c = ctx(request)
    course = c.course(course_id)
    target = _safe_file(course.path, path)
    if target.suffix.lower() != ".ipynb":
        raise HTTPException(404)
    try:
        nb = render_notebook(target)
    except (ValueError, UnicodeDecodeError) as exc:
        raise HTTPException(422, f"Не удалось открыть ноутбук: {exc}") from exc
    return c.templates.TemplateResponse(
        request, "notebook.html", {"course": course, "nb": nb, "name": target.name, "download": f"/media/{course_id}/{path}"}
    )


@router.get("/search", response_class=HTMLResponse)
def search(request: Request, q: str = "") -> Response:
    """Full-text search page."""
    c = ctx(request)
    results = c.store.search(q) if q.strip() else []
    for r in results:  # escape first, then turn FTS markers into <mark>
        r["snip_html"] = html.escape(r["snip"]).replace("[[", "<mark>").replace("]]", "</mark>")
    return c.templates.TemplateResponse(request, "search.html", {"q": q, "results": results})


def _safe_file(root: Any, path: str) -> Any:
    """Resolve ``path`` inside ``root`` (no traversal outside the course folder)."""
    root = root.resolve()
    target = (root / path).resolve()
    if root not in target.parents or not target.is_file():
        raise HTTPException(404)
    return target


@router.api_route("/media/{course_id}/{path:path}", methods=["GET", "HEAD"])
def media(request: Request, course_id: int, path: str) -> FileResponse:
    """Course media with Range support (video seeking)."""
    course = ctx(request).course(course_id)
    target = _safe_file(course.path, path)
    if target.suffix in (".part", ".json") or target.name == "manifest.json":
        raise HTTPException(404)
    return FileResponse(target)


@router.get("/subtitles/{course_id}/{path:path}")
def subtitles(request: Request, course_id: int, path: str) -> PlainTextResponse:
    """Subtitles as WebVTT (browsers' <track> needs VTT; SRT is converted on the fly)."""
    course = ctx(request).course(course_id)
    target = _safe_file(course.path, path)
    if target.suffix.lower() not in (".srt", ".vtt"):
        raise HTTPException(404)
    text = target.read_text(encoding="utf-8-sig", errors="replace").replace("\r\n", "\n")
    if target.suffix.lower() == ".srt":
        text = "WEBVTT\n\n" + _SRT_TIME.sub(r"\1.\2", text)
    return PlainTextResponse(text, media_type="text/vtt; charset=utf-8")
