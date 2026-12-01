"""Чтение и запись данных владельца в learning.db: отметки, заметки, ответы, позиции (раздел 9.5 ТЗ)."""

import sqlite3

from web.db import now_iso

# Таблицы с текстом владельца к шагу — одинаковой структуры
TEXT_TABLES = frozenset(['notes', 'answers', 'code_drafts'])


def get_local_passed(connection: sqlite3.Connection, course_id: int) -> set[int]:
    """ID шагов курса, отмеченных пройденными на сайте."""
    rows = connection.execute(
        'SELECT step_id FROM step_progress WHERE course_id = ? AND passed = 1',
        (course_id,),
    ).fetchall()
    return {int(row['step_id']) for row in rows}


def save_step_passed(connection: sqlite3.Connection, step_id: int, course_id: int, is_passed: bool) -> None:
    """Сохраняет локальную отметку «Пройдено» (Stepik-прогресс не меняется).

    Повторная отметка не меняет updated_at: по нему статистика определяет день, когда шаг пройден.
    """
    with connection:
        connection.execute(
            'INSERT INTO step_progress(step_id, course_id, passed, updated_at) VALUES (?, ?, ?, ?) '
            'ON CONFLICT(step_id) DO UPDATE SET passed = excluded.passed, updated_at = excluded.updated_at '
            'WHERE passed != excluded.passed',
            (step_id, course_id, int(is_passed), now_iso()),
        )


def get_step_text(connection: sqlite3.Connection, table: str, step_id: int) -> tuple[str, str | None]:
    """Текст заметки или ответа и время изменения; пустой текст и None, если записи нет."""
    _check_text_table(table)
    row = connection.execute(f'SELECT text, updated_at FROM {table} WHERE step_id = ?', (step_id,)).fetchone()
    if row is None:
        return '', None
    return str(row['text']), str(row['updated_at'])


def save_step_text(connection: sqlite3.Connection, table: str, step_id: int, course_id: int, text: str) -> str:
    """Сохраняет заметку или ответ к шагу; пустой текст тоже сохраняется. Возвращает updated_at."""
    _check_text_table(table)
    updated_at = now_iso()
    with connection:
        connection.execute(
            f'INSERT INTO {table}(step_id, course_id, text, updated_at) VALUES (?, ?, ?, ?) '
            'ON CONFLICT(step_id) DO UPDATE SET text = excluded.text, updated_at = excluded.updated_at',
            (step_id, course_id, text, updated_at),
        )
    return updated_at


def get_noted_steps(connection: sqlite3.Connection, course_id: int) -> set[int]:
    """ID шагов курса с непустой заметкой."""
    rows = connection.execute(
        "SELECT step_id FROM notes WHERE course_id = ? AND text != ''",
        (course_id,),
    ).fetchall()
    return {int(row['step_id']) for row in rows}


def get_video_position(connection: sqlite3.Connection, step_id: int) -> float:
    """Сохранённая позиция видео шага в секундах (0, если её нет)."""
    row = connection.execute('SELECT seconds FROM video_positions WHERE step_id = ?', (step_id,)).fetchone()
    return float(row['seconds']) if row is not None else 0.0


def save_video_position(connection: sqlite3.Connection, step_id: int, course_id: int, seconds: float) -> None:
    """Сохраняет позицию видео шага."""
    with connection:
        connection.execute(
            'INSERT INTO video_positions(step_id, course_id, seconds, updated_at) VALUES (?, ?, ?, ?) '
            'ON CONFLICT(step_id) DO UPDATE SET seconds = excluded.seconds, updated_at = excluded.updated_at',
            (step_id, course_id, seconds, now_iso()),
        )


def get_last_viewed(connection: sqlite3.Connection, course_id: int) -> int | None:
    """ID последнего открытого шага курса или None."""
    row = connection.execute('SELECT step_id FROM last_viewed WHERE course_id = ?', (course_id,)).fetchone()
    return int(row['step_id']) if row is not None else None


def save_last_viewed(connection: sqlite3.Connection, course_id: int, step_id: int) -> None:
    """Запоминает последний открытый шаг курса."""
    with connection:
        connection.execute(
            'INSERT INTO last_viewed(course_id, step_id, updated_at) VALUES (?, ?, ?) '
            'ON CONFLICT(course_id) DO UPDATE SET step_id = excluded.step_id, updated_at = excluded.updated_at',
            (course_id, step_id, now_iso()),
        )


def _check_text_table(table: str) -> None:
    """Проверяет, что имя таблицы — из белого списка (оно подставляется в SQL)."""
    if table not in TEXT_TABLES:
        raise ValueError(f'Неизвестная таблица текста шага: {table}')
