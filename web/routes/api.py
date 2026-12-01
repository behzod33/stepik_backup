"""JSON API сайта (таблица 9.3 ТЗ). Несуществующий курс или шаг — 404 с {"detail": ...}."""

import sqlite3
from typing import Annotated

from fastapi import APIRouter, HTTPException, Query

from web import store
from web.archive import is_own_id, list_course_steps, read_step_json
from web.attempts import NoAttemptsLeftError, build_task_state, submit_answer
from web.deps import NOT_FOUND, ConnectionDep, PathsDep, SitePaths, require_course, require_step
from web.own_tasks import has_task
from web.schemas import (
    CourseDetailOut,
    CourseProgressOut,
    CourseSummaryOut,
    LastViewedIn,
    LastViewedOut,
    PassedIn,
    SearchHitOut,
    StepOut,
    StepProgressOut,
    TaskAnswerIn,
    TaskCheckOut,
    TextIn,
    TextOut,
    VideoPositionIn,
    VideoPositionOut,
)
from web.search import refresh_search_index
from web.step_view import build_step_view
from web.views import (
    build_course_detail,
    build_course_progress,
    build_search_hits,
    list_course_summaries,
)

router = APIRouter(prefix='/api')

DEFAULT_SEARCH_LIMIT = 20
MAX_SEARCH_LIMIT = 100
MAX_QUERY_LENGTH = 200
UNPROCESSABLE = 422
CONFLICT = 409


@router.get('/courses')
def get_courses(paths: PathsDep, connection: ConnectionDep) -> list[CourseSummaryOut]:
    """Список загруженных курсов с прогрессом."""
    return list_course_summaries(connection, paths.course_roots, paths.catalog_dir)


@router.get('/courses/{course_id}')
def get_course(course_id: int, paths: PathsDep, connection: ConnectionDep) -> CourseDetailOut:
    """Структура курса из syllabus.json с отметками прохождения."""
    return build_course_detail(connection, require_course(paths, course_id))


@router.get('/steps/{step_id}')
def get_step(step_id: int, paths: PathsDep, connection: ConnectionDep) -> StepOut:
    """Данные шага для отображения."""
    course, lesson, step = require_step(paths, step_id)
    return build_step_view(connection, course, lesson, step)


@router.get('/search')
def search(
    paths: PathsDep,
    connection: ConnectionDep,
    query: Annotated[str, Query(alias='q', max_length=MAX_QUERY_LENGTH)] = '',
    limit: Annotated[int, Query(ge=1, le=MAX_SEARCH_LIMIT)] = DEFAULT_SEARCH_LIMIT,
) -> list[SearchHitOut]:
    """Полнотекстовый поиск по шагам всех курсов."""
    refresh_search_index(connection, paths.db_path, paths.course_roots)
    return build_search_hits(connection, paths.course_roots, query, limit)


@router.get('/progress/{course_id}')
def get_progress(course_id: int, paths: PathsDep, connection: ConnectionDep) -> CourseProgressOut:
    """Прогресс по шагам курса."""
    return build_course_progress(connection, require_course(paths, course_id))


@router.put('/progress/{step_id}')
def put_progress(step_id: int, data: PassedIn, paths: PathsDep, connection: ConnectionDep) -> StepProgressOut:
    """Ставит или снимает локальную отметку «Пройдено»; прогресс Stepik не меняется."""
    course, _lesson, _step = require_step(paths, step_id)
    store.save_step_passed(connection, step_id, course.course_id, data.passed)
    is_stepik_passed = step_id in course.stepik_passed
    return StepProgressOut(
        step_id=step_id,
        passed=data.passed or is_stepik_passed,
        local_passed=data.passed,
        stepik_passed=is_stepik_passed,
    )


@router.post('/tasks/{step_id}/check')
def check_task(step_id: int, data: TaskAnswerIn, paths: PathsDep, connection: ConnectionDep) -> TaskCheckOut:
    """Проверяет задание своего урока; верный ответ отмечает шаг пройденным. Задания Stepik не проверяются."""
    course, lesson, step = require_step(paths, step_id)
    if not is_own_id(course.course_id):
        raise HTTPException(UNPROCESSABLE, 'Задания Stepik проверяются только на Stepik')
    step_json = read_step_json(course, lesson, step) or {}
    if not has_task(step['type'], step_json.get('source') or {}):
        raise HTTPException(UNPROCESSABLE, 'У этого шага нет задания для проверки')
    try:
        is_correct = submit_answer(connection, course, step['type'], step_json, data)
    except ValueError as error:
        raise HTTPException(UNPROCESSABLE, str(error)) from error
    except NoAttemptsLeftError as error:
        raise HTTPException(CONFLICT, str(error)) from error
    state = build_task_state(connection, course, step['type'], step_json)
    if state is None:
        raise HTTPException(NOT_FOUND, f'Задание шага {step_id} не найдено')
    return TaskCheckOut(correct=is_correct, state=state)


@router.get('/notes/{step_id}')
def get_note(step_id: int, paths: PathsDep, connection: ConnectionDep) -> TextOut:
    """Заметка к шагу."""
    return _read_text(paths, connection, 'notes', step_id)


@router.put('/notes/{step_id}')
def put_note(step_id: int, data: TextIn, paths: PathsDep, connection: ConnectionDep) -> TextOut:
    """Сохраняет заметку к шагу (до 100 000 символов)."""
    return _write_text(paths, connection, 'notes', step_id, data.text)


@router.get('/answers/{step_id}')
def get_answer(step_id: int, paths: PathsDep, connection: ConnectionDep) -> TextOut:
    """Поле «Мой ответ» шага."""
    return _read_text(paths, connection, 'answers', step_id)


@router.put('/answers/{step_id}')
def put_answer(step_id: int, data: TextIn, paths: PathsDep, connection: ConnectionDep) -> TextOut:
    """Сохраняет «Мой ответ»; ответ не проверяется и на Stepik не отправляется."""
    return _write_text(paths, connection, 'answers', step_id, data.text)


@router.get('/video-position/{step_id}')
def get_video_position(step_id: int, paths: PathsDep, connection: ConnectionDep) -> VideoPositionOut:
    """Сохранённая позиция видео шага."""
    require_step(paths, step_id)
    return VideoPositionOut(step_id=step_id, seconds=store.get_video_position(connection, step_id))


@router.put('/video-position/{step_id}')
def put_video_position(
    step_id: int,
    data: VideoPositionIn,
    paths: PathsDep,
    connection: ConnectionDep,
) -> VideoPositionOut:
    """Сохраняет позицию видео шага."""
    course, _lesson, _step = require_step(paths, step_id)
    store.save_video_position(connection, step_id, course.course_id, data.seconds)
    return VideoPositionOut(step_id=step_id, seconds=data.seconds)


@router.put('/last-viewed/{course_id}')
def put_last_viewed(course_id: int, data: LastViewedIn, paths: PathsDep, connection: ConnectionDep) -> LastViewedOut:
    """Запоминает последний открытый шаг курса (для «Продолжить с места остановки»)."""
    course = require_course(paths, course_id)
    step_ids = {step['step_id'] for step in list_course_steps(course)}
    if data.step_id not in step_ids:
        raise HTTPException(NOT_FOUND, f'Шаг {data.step_id} не найден в курсе {course_id}')
    store.save_last_viewed(connection, course_id, data.step_id)
    return LastViewedOut(course_id=course_id, step_id=data.step_id)


def _read_text(paths: SitePaths, connection: sqlite3.Connection, table: str, step_id: int) -> TextOut:
    """Заметка или ответ шага; 404 — если шага нет в архиве."""
    require_step(paths, step_id)
    text, updated_at = store.get_step_text(connection, table, step_id)
    return TextOut(step_id=step_id, text=text, updated_at=updated_at)


def _write_text(
    paths: SitePaths,
    connection: sqlite3.Connection,
    table: str,
    step_id: int,
    text: str,
) -> TextOut:
    """Сохраняет заметку или ответ шага; 404 — если шага нет в архиве."""
    course, _lesson, _step = require_step(paths, step_id)
    updated_at = store.save_step_text(connection, table, step_id, course.course_id, text)
    return TextOut(step_id=step_id, text=text, updated_at=updated_at)
