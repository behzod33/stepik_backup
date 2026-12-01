"""Общие зависимости маршрутов: пути сайта, соединение с базой, поиск курса и шага или 404."""

import sqlite3
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated

from fastapi import Depends, HTTPException, Request
from fastapi.templating import Jinja2Templates

from web.archive import (
    CourseArchive,
    CourseRoots,
    LessonEntry,
    StepEntry,
    find_course,
    find_step,
    is_own_id,
)
from web.db import connect_db

WEB_DIR = Path(__file__).resolve().parent
TEMPLATES = Jinja2Templates(directory=WEB_DIR / 'templates')
NOT_FOUND = 404


@dataclass(frozen=True)
class SitePaths:
    """Папки, с которыми работает сайт."""

    courses_dir: Path
    data_dir: Path
    catalog_dir: Path
    db_path: Path
    own_courses_dir: Path
    # None — автоматические копии своих курсов выключены (так сайт создаётся в тестах)
    backups_dir: Path | None

    @property
    def course_roots(self) -> CourseRoots:
        """Где сайт ищет курсы: архив Stepik и свои курсы."""
        return self.courses_dir, self.own_courses_dir


def get_paths(request: Request) -> SitePaths:
    """Пути сайта, сохранённые в приложении при создании."""
    paths: SitePaths = request.app.state.paths
    return paths


def get_connection(request: Request) -> Iterator[sqlite3.Connection]:
    """Соединение с learning.db на время запроса (зависимость FastAPI)."""
    connection = connect_db(get_paths(request).db_path)
    try:
        yield connection
    finally:
        connection.close()


def require_course(paths: SitePaths, course_id: int) -> CourseArchive:
    """Курс из архива или 404."""
    course = find_course(paths.course_roots, course_id)
    if course is None:
        raise HTTPException(NOT_FOUND, f'Курс {course_id} не найден в локальном архиве')
    return course


def require_own_course(paths: SitePaths, course_id: int) -> CourseArchive:
    """Свой курс или 404: курсы из архива Stepik менять нельзя."""
    if not is_own_id(course_id):
        raise HTTPException(NOT_FOUND, f'Курс {course_id} загружен со Stepik, его нельзя менять')
    return require_course(paths, course_id)


def require_step(paths: SitePaths, step_id: int) -> tuple[CourseArchive, LessonEntry, StepEntry]:
    """Курс, урок и шаг по ID шага или 404."""
    location = find_step(paths.course_roots, step_id)
    if location is None:
        raise HTTPException(NOT_FOUND, f'Шаг {step_id} не найден в локальном архиве')
    return location


PathsDep = Annotated[SitePaths, Depends(get_paths)]
ConnectionDep = Annotated[sqlite3.Connection, Depends(get_connection)]
