"""Свои курсы: страницы редактора и их API, только с этого компьютера (раздел 9.7 ТЗ)."""

import os
import sqlite3
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path, PurePath
from typing import Annotated, Any

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, Response
from starlette.concurrency import run_in_threadpool
from starlette.requests import ClientDisconnect

import config
from utils import replace_file, safe_name
from web import authoring
from web.archive import find_lesson, list_courses
from web.authoring import ItemKind
from web.catalog_view import build_catalog_cards
from web.deps import (
    NOT_FOUND,
    TEMPLATES,
    ConnectionDep,
    PathsDep,
    SitePaths,
    require_course,
    require_own_course,
)
from web.lesson_import import parse_lesson_file
from web.own_backup import backup_after_edit
from web.own_schemas import (
    CopyLessonIn,
    CourseIn,
    ImportLessonIn,
    MoveIn,
    NewStepIn,
    PreviewOut,
    SavedOut,
    StepDraftIn,
    TitleIn,
)
from web.own_tasks import ANSWER_FIELDS, has_task
from web.render import render_step_html
from web.routes.tools import require_local_request
from web.schemas import MAX_TITLE_LENGTH
from web.search import reindex_changed_courses
from web.step_view import STEP_TYPE_LABELS
from web.views import list_course_summaries, read_catalog

UNPROCESSABLE = 422
TOO_LARGE = 413
BAD_REQUEST = 400
MAX_UPLOAD_BYTES = 4 * 1024**3
PART_SUFFIX = '.part'
UPLOAD_ID_LENGTH = 12
# Папка файла по расширению. HTML и SVG не принимаются: в них могут быть скрипты
UPLOAD_FOLDERS = {
    **dict.fromkeys(['.png', '.jpg', '.jpeg', '.gif', '.webp'], 'images'),
    **dict.fromkeys(['.mp4', '.webm'], 'videos'),
    **dict.fromkeys(['.pdf', '.zip', '.txt', '.csv', '.ipynb', '.docx', '.xlsx', '.pptx'], 'attachments'),
}


@dataclass(frozen=True)
class ItemRef:
    """Модуль, урок или шаг из адреса запроса."""

    course_id: int
    kind: ItemKind
    item_id: int


def schedule_backup(request: Request, paths: PathsDep, tasks: BackgroundTasks) -> None:
    """После успешной правки создаёт копию своих курсов, не задерживая ответ."""
    if request.method != 'GET' and paths.backups_dir is not None:
        tasks.add_task(backup_after_edit, paths.own_courses_dir, paths.backups_dir, config.DB_BACKUPS_KEEP)


ItemDep = Annotated[ItemRef, Depends()]
router = APIRouter(dependencies=[Depends(require_local_request), Depends(schedule_backup)])


@router.get('/teach', response_class=HTMLResponse)
def teach_page(request: Request, paths: PathsDep, connection: ConnectionDep) -> Response:
    """Свои курсы на сайте, курсы, которые владелец преподаёт на Stepik, и форма нового курса."""
    stepik_courses = list_course_summaries(connection, (paths.courses_dir,), paths.catalog_dir)
    cards = build_catalog_cards(read_catalog(paths.catalog_dir), stepik_courses, set())
    context = {
        'courses': list_course_summaries(connection, (paths.own_courses_dir,), paths.catalog_dir),
        'stepik_cards': [card for card in cards if card.is_teaching],
    }
    return TEMPLATES.TemplateResponse(request, 'teach.html', context)


@router.get('/teach/{course_id}', response_class=HTMLResponse)
def teach_course_page(request: Request, course_id: int, paths: PathsDep) -> Response:
    """Редактор курса: модули, уроки, импорт и копирование уроков."""
    course = require_own_course(paths, course_id)
    with _http_errors():
        syllabus = authoring.read_syllabus(course.course_dir)
    sources = [item for item in list_courses(paths.course_roots) if item.course_id != course_id]
    context = {'course': course, 'syllabus': syllabus, 'sources': sources}
    return TEMPLATES.TemplateResponse(request, 'teach_course.html', context)


@router.get('/teach/{course_id}/lesson/{lesson_id}', response_class=HTMLResponse)
def teach_lesson_page(
    request: Request,
    course_id: int,
    lesson_id: int,
    paths: PathsDep,
    step_id: Annotated[int | None, Query(alias='step')] = None,
) -> Response:
    """Редактор урока: список шагов и содержимое выбранного (по умолчанию первого) шага."""
    course = require_own_course(paths, course_id)
    lesson = find_lesson(course, lesson_id)
    if lesson is None:
        raise HTTPException(NOT_FOUND, f'Урок {lesson_id} не найден')
    selected = next((step for step in lesson['steps'] if step['step_id'] == step_id), None)
    if selected is None and lesson['steps']:
        selected = lesson['steps'][0]
    context: dict[str, Any] = {
        'course': course,
        'lesson': lesson,
        'selected': selected,
        'step_labels': STEP_TYPE_LABELS,
        'accept': ','.join(UPLOAD_FOLDERS),
    }
    if selected is not None:
        with _http_errors():
            source = authoring.read_step(course.course_dir, selected['step_id'])['source']
        context['source'] = source
        context['has_task'] = has_task(selected['type'], source)
        context['is_task_type'] = selected['type'] in ANSWER_FIELDS
    return TEMPLATES.TemplateResponse(request, 'teach_lesson.html', context)


@router.post('/api/teach/courses')
def create_course(body: CourseIn, paths: PathsDep) -> SavedOut:
    """Создаёт курс."""
    course_id = authoring.create_course(paths.own_courses_dir, body.title, body.summary)
    return SavedOut(url=f'/teach/{course_id}')


@router.put('/api/teach/courses/{course_id}')
def update_course(course_id: int, body: CourseIn, paths: PathsDep) -> SavedOut:
    """Меняет название и описание курса."""
    with _http_errors():
        authoring.update_course(_own_dir(paths, course_id), body.title, body.summary)
    return SavedOut(url=f'/teach/{course_id}')


@router.post('/api/teach/courses/{course_id}/sections')
def add_section(course_id: int, body: TitleIn, paths: PathsDep) -> SavedOut:
    """Добавляет модуль."""
    with _http_errors():
        authoring.add_section(_own_dir(paths, course_id), body.title)
    return SavedOut(url=f'/teach/{course_id}')


@router.post('/api/teach/courses/{course_id}/sections/{section_id}/lessons')
def add_lesson(course_id: int, section_id: int, body: TitleIn, paths: PathsDep) -> SavedOut:
    """Добавляет урок с одним пустым шагом теории."""
    with _http_errors():
        contents = [authoring.build_new_step('text')]
        lesson_id = authoring.add_lesson(_own_dir(paths, course_id), section_id, body.title, contents)
    return SavedOut(url=_lesson_url(course_id, lesson_id))


@router.post('/api/teach/courses/{course_id}/sections/{section_id}/import')
def import_lesson(
    course_id: int, section_id: int, body: ImportLessonIn, paths: PathsDep, connection: ConnectionDep
) -> SavedOut:
    """Добавляет готовый урок из файла."""
    with _http_errors():
        title, drafts = parse_lesson_file(body.file_name, body.text)
        contents = [authoring.build_step_content('text', draft) for draft in drafts]
        lesson_id = authoring.add_lesson(_own_dir(paths, course_id), section_id, title, contents)
    _reindex(connection, paths)
    return SavedOut(url=_lesson_url(course_id, lesson_id))


@router.post('/api/teach/courses/{course_id}/sections/{section_id}/copy')
def copy_lesson(
    course_id: int, section_id: int, body: CopyLessonIn, paths: PathsDep, connection: ConnectionDep
) -> SavedOut:
    """Копирует урок из другого курса; исходный курс не меняется."""
    source_course = require_course(paths, body.course_id)
    source_lesson = find_lesson(source_course, body.lesson_id)
    if source_lesson is None:
        raise HTTPException(NOT_FOUND, f'Урок {body.lesson_id} не найден')
    contents = authoring.copy_lesson_steps(source_course, source_lesson)
    if not contents:
        raise HTTPException(UNPROCESSABLE, 'В этом уроке нет доступных шагов')
    with _http_errors():
        target_dir = _own_dir(paths, course_id)
        lesson_id = authoring.add_lesson(target_dir, section_id, source_lesson['title'], contents)
    _reindex(connection, paths)
    return SavedOut(url=_lesson_url(course_id, lesson_id))


@router.post('/api/teach/courses/{course_id}/lessons/{lesson_id}/steps')
def add_step(course_id: int, lesson_id: int, body: NewStepIn, paths: PathsDep) -> SavedOut:
    """Добавляет шаг в конец урока."""
    with _http_errors():
        content = authoring.build_new_step(body.type)
        step_id = authoring.add_step(_own_dir(paths, course_id), lesson_id, content)
    return SavedOut(url=f'{_lesson_url(course_id, lesson_id)}?step={step_id}')


@router.put('/api/teach/courses/{course_id}/steps/{step_id}')
def save_step(
    course_id: int, step_id: int, body: StepDraftIn, paths: PathsDep, connection: ConnectionDep
) -> dict[str, bool]:
    """Сохраняет содержимое шага и обновляет поиск."""
    with _http_errors():
        authoring.save_step(_own_dir(paths, course_id), step_id, body)
    _reindex(connection, paths)
    return {'saved': True}


@router.post('/api/teach/courses/{course_id}/preview')
def preview_text(course_id: int, body: StepDraftIn, paths: PathsDep) -> PreviewOut:
    """Показывает текст шага так же, как на странице урока, но ничего не сохраняет."""
    course = require_own_course(paths, course_id)
    return PreviewOut(html=render_step_html(authoring.build_text_html(body), course))


@router.put('/api/teach/courses/{course_id}/items/{kind}/{item_id}')
def rename_item(item: ItemDep, body: TitleIn, paths: PathsDep, connection: ConnectionDep) -> SavedOut:
    """Переименовывает модуль или урок."""
    if item.kind == 'step':
        raise HTTPException(UNPROCESSABLE, 'У шага нет названия')
    with _http_errors():
        authoring.rename_item(_own_dir(paths, item.course_id), item.kind, item.item_id, body.title)
    _reindex(connection, paths)
    return SavedOut(url='')


@router.post('/api/teach/courses/{course_id}/items/{kind}/{item_id}/move')
def move_item(item: ItemDep, body: MoveIn, paths: PathsDep, connection: ConnectionDep) -> SavedOut:
    """Передвигает модуль, урок или шаг на одно место."""
    with _http_errors():
        authoring.move_item(_own_dir(paths, item.course_id), item.kind, item.item_id, body.offset)
    _reindex(connection, paths)
    return SavedOut(url='')


@router.delete('/api/teach/courses/{course_id}/items/{kind}/{item_id}')
def remove_item(item: ItemDep, paths: PathsDep, connection: ConnectionDep) -> SavedOut:
    """Убирает модуль, урок или шаг из курса; файлы остаются на диске."""
    with _http_errors():
        authoring.remove_item(_own_dir(paths, item.course_id), item.kind, item.item_id)
    _reindex(connection, paths)
    return SavedOut(url='')


@router.put('/api/teach/courses/{course_id}/files')
async def upload_file(
    request: Request,
    course_id: int,
    paths: PathsDep,
    name: Annotated[str, Query(min_length=1, max_length=MAX_TITLE_LENGTH)],
) -> SavedOut:
    """Сохраняет картинку, видео или вложение; тело запроса — сам файл (без multipart и новых зависимостей)."""
    course_dir = _own_dir(paths, course_id)
    suffix = PurePath(name).suffix.lower()
    folder = UPLOAD_FOLDERS.get(suffix)
    if folder is None:
        raise HTTPException(UNPROCESSABLE, f'Такие файлы не поддерживаются. Подходят: {", ".join(UPLOAD_FOLDERS)}')
    # имя всегда новое, поэтому загрузка не может заменить существующий файл
    file_name = f'{uuid.uuid4().hex[:UPLOAD_ID_LENGTH]}_{safe_name(PurePath(name).stem)}{suffix}'
    await _receive_file(request, course_dir / folder / file_name)
    return SavedOut(url=f'/media/{course_id}/{folder}/{file_name}')


async def _receive_file(request: Request, target: Path) -> None:
    """Пишет тело запроса в .part и переименовывает его, только когда файл получен целиком."""
    target.parent.mkdir(parents=True, exist_ok=True)
    part_path = target.with_name(target.name + PART_SUFFIX)
    size = 0
    try:
        with part_path.open('wb') as file:
            async for chunk in request.stream():
                size += len(chunk)
                if size > MAX_UPLOAD_BYTES:
                    raise HTTPException(TOO_LARGE, 'Файл больше 4 ГБ')
                await run_in_threadpool(file.write, chunk)
            file.flush()
            await run_in_threadpool(os.fsync, file.fileno())
        if size == 0:
            raise HTTPException(UNPROCESSABLE, 'Файл пустой')
        replace_file(part_path, target)
    except ClientDisconnect as error:
        raise HTTPException(BAD_REQUEST, 'Загрузка прервана') from error
    finally:
        # недокачанный файл не нужен; после успешной загрузки .part уже переименован
        part_path.unlink(missing_ok=True)


@contextmanager
def _http_errors() -> Iterator[None]:
    """Переводит ошибки редактора в ответы сайта: не найдено — 404, неверные данные — 422."""
    try:
        yield
    except LookupError as error:
        raise HTTPException(NOT_FOUND, str(error)) from error
    except ValueError as error:
        raise HTTPException(UNPROCESSABLE, str(error)) from error


def _own_dir(paths: SitePaths, course_id: int) -> Path:
    return require_own_course(paths, course_id).course_dir


def _lesson_url(course_id: int, lesson_id: int) -> str:
    return f'/teach/{course_id}/lesson/{lesson_id}'


def _reindex(connection: sqlite3.Connection, paths: SitePaths) -> None:
    """Обновляет поиск только по своим курсам: курсы Stepik здесь не меняются."""
    with connection:
        reindex_changed_courses(connection, (paths.own_courses_dir,))
