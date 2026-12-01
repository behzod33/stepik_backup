"""Попытки и баллы за задания своих уроков (раздел 9.7 ТЗ)."""

import sqlite3
from typing import Any

from web import learning_store, store
from web.archive import CourseArchive
from web.formatting import format_time
from web.notebook import render_markdown
from web.own_schemas import DEFAULT_POINTS
from web.own_tasks import describe_answer, has_task, is_answer_correct
from web.render import render_step_html
from web.schemas import AttemptOut, TaskAnswerIn, TaskStateOut

MAX_SHOWN_ATTEMPTS = 50


class NoAttemptsLeftError(RuntimeError):
    """Попытки закончились."""


def submit_answer(
    connection: sqlite3.Connection,
    course: CourseArchive,
    step_type: str,
    step_json: dict[str, Any],
    answer: TaskAnswerIn,
) -> bool:
    """Проверяет ответ и записывает попытку; верный ответ отмечает шаг пройденным.

    Ответ в неверном формате (ValueError) попытку не тратит. После верного ответа лимит не действует.
    NoAttemptsLeftError — если попыток не осталось.
    """
    step_id = int(step_json['id'])
    with connection:
        # лимит проверяется вместе с записью: несколько ответов сразу не обойдут ограничение
        connection.execute('BEGIN IMMEDIATE')
        attempts = learning_store.list_attempts(connection, step_id)
        if _count_attempts_left(step_json['source'], attempts) == 0:
            raise NoAttemptsLeftError('Попытки закончились')
        is_correct = is_answer_correct(step_type, step_json, answer)
        answer_text = describe_answer(step_type, step_json, answer)
        learning_store.add_attempt(connection, step_id, course.course_id, answer_text, is_correct)
    if is_correct:
        store.save_step_passed(connection, step_id, course.course_id, is_passed=True)
    return is_correct


def build_task_state(
    connection: sqlite3.Connection,
    course: CourseArchive,
    step_type: str,
    step_json: dict[str, Any],
) -> TaskStateOut | None:
    """Баллы, попытки и открытые пояснения; None — если у шага нет задания для проверки.

    Подсказка видна после первой ошибки, пояснение — после верного ответа или когда закончились попытки.
    """
    source = step_json.get('source') or {}
    if not has_task(step_type, source):
        return None
    attempts = learning_store.list_attempts(connection, int(step_json['id']))
    is_solved = _is_solved(attempts)
    attempts_left = _count_attempts_left(source, attempts)
    max_points = int(source.get('points', DEFAULT_POINTS))
    has_mistake = bool(attempts) and not is_solved
    is_closed = is_solved or attempts_left == 0
    return TaskStateOut(
        is_solved=is_solved,
        points=max_points if is_solved else 0,
        max_points=max_points,
        attempts_left=attempts_left,
        hint=_render_text(source.get('hint', ''), course) if has_mistake else None,
        explanation=_render_text(source.get('explanation', ''), course) if is_closed else None,
        attempts=[
            AttemptOut(
                time=format_time(str(row['updated_at'])),
                is_correct=bool(row['is_correct']),
                answer=str(row['answer']),
            )
            for row in attempts[:MAX_SHOWN_ATTEMPTS]
        ],
    )


def _is_solved(attempts: list[sqlite3.Row]) -> bool:
    return any(row['is_correct'] for row in attempts)


def _count_attempts_left(source: dict[str, Any], attempts: list[sqlite3.Row]) -> int | None:
    """Сколько попыток осталось; None — без ограничений или задание уже решено."""
    limit = int(source.get('max_attempts') or 0)
    if not limit or _is_solved(attempts):
        return None
    return max(limit - len(attempts), 0)


def _render_text(text: str, course: CourseArchive) -> str | None:
    return render_step_html(render_markdown(text), course) if text.strip() else None
