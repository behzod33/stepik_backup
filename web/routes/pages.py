"""HTML-страницы сайта (таблица 9.2 ТЗ): серверный рендеринг шаблонами Jinja2."""

import sqlite3
from typing import Annotated, Any

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response

import config
from exporters.course_groups import GROUP_TITLES
from web import learning_store, store
from web.archive import CourseArchive, LessonEntry, find_lesson, find_step_in_lesson
from web.catalog_view import build_catalog_cards, build_catalog_stats
from web.deps import NOT_FOUND, TEMPLATES, ConnectionDep, PathsDep, get_paths, require_course
from web.formatting import format_time
from web.notebook import render_notebook
from web.render import is_notebook_file
from web.routes.media import resolve_media_path
from web.routes.tools import is_local_request
from web.search import refresh_search_index
from web.step_view import STEP_TYPE_LABELS, build_step_view
from web.views import (
    build_course_detail,
    build_course_summary,
    build_search_hits,
    build_shelves,
    find_lesson_start_url,
    find_passed_steps,
    find_teaching_ids,
    find_wished_catalog_rows,
    list_course_summaries,
    read_access_statuses,
    read_catalog,
)

router = APIRouter()

SEARCH_PAGE_LIMIT = 50
MAX_QUERY_LENGTH = 200
REDIRECT_STATUS = 303
UNPROCESSABLE = 422
TAB_TITLES = {
    'all': 'Все',
    'progress': 'Прохожу',
    'finished': 'Пройдено',
    'favorite': 'Избранное',
    'wishlist': 'Хочу пройти',
    'archive': 'Архив',
}


@router.get('/', response_class=HTMLResponse)
def index_page(request: Request, paths: PathsDep, connection: ConnectionDep, tab: str = 'all') -> Response:
    """Карточки курсов по вкладкам с прогрессом, фильтром по названию и сортировкой."""
    summaries = list_course_summaries(connection, paths.course_roots, paths.catalog_dir)
    catalog = read_catalog(paths.catalog_dir)
    shelves = build_shelves(summaries)
    current_tab = tab if tab in shelves else 'all'
    wished_rows = find_wished_catalog_rows(connection, summaries, catalog)
    counts = {name: len(courses) for name, courses in shelves.items()}
    counts['wishlist'] += len(wished_rows)
    context = {
        'courses': shelves[current_tab],
        'wished_rows': wished_rows if current_tab == 'wishlist' else [],
        'tab': current_tab,
        'tabs': [(name, title, counts[name]) for name, title in TAB_TITLES.items()],
        'catalog_summary': catalog.get('summary') or {},
        'teaching_ids': find_teaching_ids(catalog),
    }
    return TEMPLATES.TemplateResponse(request, 'index.html', context)


@router.get('/catalog', response_class=HTMLResponse)
def catalog_page(request: Request, paths: PathsDep, connection: ConnectionDep) -> Response:
    """Каталог всех доступных курсов из catalog.json, включая незагруженные."""
    catalog = read_catalog(paths.catalog_dir)
    summaries = list_course_summaries(connection, (paths.courses_dir,), paths.catalog_dir)
    cards = build_catalog_cards(catalog, summaries, learning_store.list_wishlist_ids(connection))
    context = {
        'cards': cards,
        'stats': build_catalog_stats(cards),
        'generated_at': format_time(str((catalog.get('summary') or {}).get('generated_at') or '')),
        'groups': GROUP_TITLES,
        # команды доступны только на этом компьютере, на других устройствах кнопок скачивания нет
        'can_run': is_local_request(request),
    }
    return TEMPLATES.TemplateResponse(request, 'catalog.html', context)


@router.get('/course/{course_id}', response_class=HTMLResponse)
def course_page(request: Request, course_id: int, paths: PathsDep, connection: ConnectionDep) -> Response:
    """Оглавление курса: модули → уроки, отметки пройденных, «Продолжить с места остановки»."""
    course = require_course(paths, course_id)
    access = read_access_statuses(paths.catalog_dir).get(course_id)
    context = {
        'summary': build_course_summary(connection, course, access),
        'detail': build_course_detail(connection, course),
        'is_teaching': course_id in find_teaching_ids(read_catalog(paths.catalog_dir)),
    }
    return TEMPLATES.TemplateResponse(request, 'course.html', context)


@router.get('/course/{course_id}/lesson/{lesson_id}')
def lesson_redirect(course_id: int, lesson_id: int, paths: PathsDep, connection: ConnectionDep) -> RedirectResponse:
    """Перенаправляет на первый непройденный шаг урока (или на первый шаг)."""
    course = require_course(paths, course_id)
    url = find_lesson_start_url(connection, course, lesson_id)
    if url is None:
        raise HTTPException(NOT_FOUND, f'Урок {lesson_id} не найден в курсе {course_id}')
    return RedirectResponse(url, status_code=REDIRECT_STATUS)


@router.get('/course/{course_id}/lesson/{lesson_id}/step/{position}', response_class=HTMLResponse)
def step_page(
    request: Request,
    course_id: int,
    lesson_id: int,
    position: int,
    connection: ConnectionDep,
) -> Response:
    """Шаг: боковая панель урока, содержимое, навигация, отметка, заметка и «Мой ответ»."""
    course = require_course(get_paths(request), course_id)
    lesson = find_lesson(course, lesson_id)
    step = find_step_in_lesson(lesson, position) if lesson is not None else None
    if lesson is None or step is None:
        raise HTTPException(NOT_FOUND, f'Шаг {position} урока {lesson_id} не найден')
    context = {
        'course': course,
        'lesson': lesson,
        'detail': build_course_detail(connection, course),
        'summary': build_course_summary(connection, course, access=None),
        'sidebar': _build_sidebar(connection, course, lesson),
        'step': build_step_view(connection, course, lesson, step),
        'is_python_enabled': config.PYODIDE_ENABLED,
    }
    return TEMPLATES.TemplateResponse(request, 'step.html', context)


@router.get('/course/{course_id}/notebook/{path:path}', response_class=HTMLResponse)
def notebook_page(request: Request, course_id: int, path: str, paths: PathsDep) -> Response:
    """Просмотр .ipynb-вложения без запуска кода; рядом ссылка на скачивание оригинала."""
    course = require_course(paths, course_id)
    target = resolve_media_path(course.course_dir, path)
    relative_path = target.relative_to(course.course_dir.resolve()).as_posix() if target is not None else ''
    if target is None or not is_notebook_file(course, relative_path):
        raise HTTPException(NOT_FOUND, 'Ноутбук не найден')
    try:
        notebook = render_notebook(target)
    except ValueError as error:
        raise HTTPException(UNPROCESSABLE, f'Не удалось открыть ноутбук: {error}') from error
    context = {
        'course': course,
        'notebook': notebook,
        'name': target.name,
        'download_url': f'/media/{course_id}/{relative_path}',
    }
    return TEMPLATES.TemplateResponse(request, 'notebook.html', context)


@router.get('/search', response_class=HTMLResponse)
def search_page(
    request: Request,
    paths: PathsDep,
    connection: ConnectionDep,
    query: Annotated[str, Query(alias='q', max_length=MAX_QUERY_LENGTH)] = '',
) -> Response:
    """Результаты полнотекстового поиска с фрагментом текста и ссылкой на шаг."""
    refresh_search_index(connection, paths.db_path, paths.course_roots)
    hits = build_search_hits(connection, paths.course_roots, query, SEARCH_PAGE_LIMIT) if query.strip() else []
    context = {'q': query, 'hits': hits, 'limit': SEARCH_PAGE_LIMIT}
    return TEMPLATES.TemplateResponse(request, 'search.html', context)


def _build_sidebar(connection: sqlite3.Connection, course: CourseArchive, lesson: LessonEntry) -> list[dict[str, Any]]:
    """Шаги урока для боковой панели: номер, тип, отметка прохождения, наличие заметки."""
    passed = find_passed_steps(connection, course)
    noted = store.get_noted_steps(connection, course.course_id)
    return [
        {
            'position': step['position'],
            'step_id': step['step_id'],
            'type': step['type'],
            'type_label': STEP_TYPE_LABELS.get(step['type'], step['type'] or 'Шаг'),
            'is_passed': step['step_id'] in passed,
            'has_note': step['step_id'] in noted,
        }
        for step in lesson['steps']
    ]
