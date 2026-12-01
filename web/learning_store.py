"""Попытки, отметки курсов и цель на день в learning.db (раздел 9.5 ТЗ)."""

import sqlite3
import uuid
from datetime import date
from typing import Any

from web.db import now_iso
from web.schemas import CourseMarks

DAILY_GOAL_NAME = 'daily_goal'
DEFAULT_DAILY_GOAL = 5
MARK_COLUMNS = ('is_favorite', 'is_wishlist', 'is_archived', 'rating', 'review', 'deadline')


def list_attempts(connection: sqlite3.Connection, step_id: int) -> list[sqlite3.Row]:
    """Попытки шага от новых к старым."""
    return connection.execute(
        'SELECT answer, is_correct, updated_at FROM task_attempts '
        'WHERE step_id = ? ORDER BY updated_at DESC, rowid DESC',
        (step_id,),
    ).fetchall()


def add_attempt(connection: sqlite3.Connection, step_id: int, course_id: int, answer: str, is_correct: bool) -> None:
    """Добавляет попытку в текущую транзакцию: число попыток и новая запись должны проверяться вместе."""
    connection.execute(
        'INSERT INTO task_attempts(attempt_id, step_id, course_id, answer, is_correct, updated_at) '
        'VALUES (?, ?, ?, ?, ?, ?)',
        (uuid.uuid4().hex, step_id, course_id, answer, int(is_correct), now_iso()),
    )


def get_solved_steps(connection: sqlite3.Connection, course_id: int) -> set[int]:
    """ID шагов курса, на которые есть верный ответ."""
    rows = connection.execute(
        'SELECT DISTINCT step_id FROM task_attempts WHERE course_id = ? AND is_correct = 1',
        (course_id,),
    ).fetchall()
    return {int(row['step_id']) for row in rows}


def get_marks(connection: sqlite3.Connection, course_id: int) -> CourseMarks:
    """Отметки курса; если их нет — значения по умолчанию."""
    row = connection.execute('SELECT * FROM course_marks WHERE course_id = ?', (course_id,)).fetchone()
    return _build_marks(row) if row is not None else CourseMarks()


def list_wishlist_ids(connection: sqlite3.Connection) -> set[int]:
    """ID курсов из списка «Хочу пройти», включая нескачанные."""
    rows = connection.execute('SELECT course_id FROM course_marks WHERE is_wishlist = 1').fetchall()
    return {int(row['course_id']) for row in rows}


def save_marks(connection: sqlite3.Connection, course_id: int, changes: dict[str, Any]) -> CourseMarks:
    """Меняет только переданные отметки и возвращает все отметки курса."""
    with connection:
        # блокировка до чтения: одновременная правка другого поля не потеряется
        connection.execute('BEGIN IMMEDIATE')
        marks = get_marks(connection, course_id).model_copy(update=changes)
        values = marks.model_dump()
        values['deadline'] = marks.deadline.isoformat() if marks.deadline else ''
        connection.execute(
            f'INSERT OR REPLACE INTO course_marks(course_id, {", ".join(MARK_COLUMNS)}, updated_at) '
            'VALUES (?, ?, ?, ?, ?, ?, ?, ?)',
            (course_id, *[values[column] for column in MARK_COLUMNS], now_iso()),
        )
    return marks


def get_daily_goal(connection: sqlite3.Connection) -> int:
    """Сколько шагов владелец хочет проходить в день."""
    row = connection.execute('SELECT value FROM settings WHERE name = ?', (DAILY_GOAL_NAME,)).fetchone()
    is_valid = row is not None and str(row['value']).isdigit() and int(row['value']) > 0
    return int(row['value']) if is_valid else DEFAULT_DAILY_GOAL


def save_daily_goal(connection: sqlite3.Connection, steps: int) -> None:
    """Сохраняет цель на день."""
    with connection:
        connection.execute(
            'INSERT OR REPLACE INTO settings(name, value, updated_at) VALUES (?, ?, ?)',
            (DAILY_GOAL_NAME, str(steps), now_iso()),
        )


def list_pass_times(connection: sqlite3.Connection) -> list[tuple[int, str]]:
    """Курс и время UTC для каждого шага, отмеченного пройденным на сайте."""
    rows = connection.execute('SELECT course_id, updated_at FROM step_progress WHERE passed = 1').fetchall()
    return [(int(row['course_id']), str(row['updated_at'])) for row in rows]


def _build_marks(row: sqlite3.Row) -> CourseMarks:
    """Строка базы → отметки; неверный срок из импортированного файла пропускается."""
    try:
        deadline = date.fromisoformat(row['deadline']) if row['deadline'] else None
    except ValueError:
        deadline = None
    return CourseMarks(
        is_favorite=bool(row['is_favorite']),
        is_wishlist=bool(row['is_wishlist']),
        is_archived=bool(row['is_archived']),
        rating=int(row['rating']),
        review=str(row['review']),
        deadline=deadline,
    )
