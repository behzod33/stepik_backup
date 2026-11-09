"""Общие зависимости маршрутов: пути сайта, соединение с базой, поиск курса и шага или 404."""

import sqlite3
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated

from fastapi import Depends, HTTPException, Request
from fastapi.templating import Jinja2Templates

from web.archive import CourseArchive, LessonEntry, StepEntry, find_course, find_step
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
    course = find_course(paths.courses_dir, course_id)
    if course is None:
        raise HTTPException(NOT_FOUND, f'Курс {course_id} не найден в локальном архиве')
    return course


def require_step(paths: SitePaths, step_id: int) -> tuple[CourseArchive, LessonEntry, StepEntry]:
    """Курс, урок и шаг по ID шага или 404."""
    location = find_step(paths.courses_dir, step_id)
    if location is None:
        raise HTTPException(NOT_FOUND, f'Шаг {step_id} не найден в локальном архиве')
    return location


PathsDep = Annotated[SitePaths, Depends(get_paths)]
ConnectionDep = Annotated[sqlite3.Connection, Depends(get_connection)]
