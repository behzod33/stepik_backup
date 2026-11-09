"""Полнотекстовый поиск по шагам архива: FTS5 или запасная таблица с LIKE (раздел 9.5 ТЗ)."""

import logging
import re
import sqlite3
from pathlib import Path
from typing import Any, TypedDict

from bs4 import BeautifulSoup

from storage.manifest import MANIFEST_NAME
from utils import sha256_file
from web.archive import CourseArchive, LessonEntry, StepEntry, list_courses, read_step_json

logger = logging.getLogger(__name__)

FTS_TABLE = 'steps_fts'
FALLBACK_TABLE = 'steps_text'
FTS_MODULE = 'fts5'
SEARCH_COLUMNS = ('course_id', 'lesson_id', 'step_id', 'position', 'title', 'body')
SNIPPET_RADIUS = 80
SNIPPET_TOKENS = 24
MARK_START = '[['
MARK_END = ']]'
ELLIPSIS = ' … '
WORD_PATTERN = re.compile(r'\w+', flags=re.UNICODE)
CASEFOLD_FUNCTION = 'py_casefold'


class SearchRow(TypedDict):
    """Найденный шаг: где он и фрагмент текста с маркерами [[ ]] вокруг совпадений."""

    course_id: int
    lesson_id: int
    step_id: int
    position: int
    title: str
    snippet: str


def create_search_table(connection: sqlite3.Connection) -> None:
    """Создаёт steps_fts (FTS5); если FTS5 нет в SQLite — таблицу steps_text для поиска через LIKE."""
    try:
        connection.execute(
            f'CREATE VIRTUAL TABLE {FTS_TABLE} USING {FTS_MODULE}('
            'course_id UNINDEXED, lesson_id UNINDEXED, step_id UNINDEXED, position UNINDEXED, '
            "title, body, tokenize = 'unicode61 remove_diacritics 2')",
        )
    except sqlite3.OperationalError as error:
        logger.warning('В SQLite нет FTS5 (%s): поиск работает через LIKE по таблице %s', error, FALLBACK_TABLE)
        connection.execute(
            f'CREATE TABLE {FALLBACK_TABLE} ('
            'course_id INTEGER NOT NULL, lesson_id INTEGER NOT NULL, step_id INTEGER NOT NULL, '
            'position INTEGER NOT NULL, title TEXT NOT NULL, body TEXT NOT NULL)',
        )


def reindex_changed_courses(connection: sqlite3.Connection, courses_dir: Path) -> int:
    """Переиндексирует курсы, у которых SHA-256 manifest.json отличается от index_state. Возвращает их число."""
    table = find_search_table(connection)
    known_hashes = {
        int(row['course_id']): str(row['manifest_sha256'])
        for row in connection.execute('SELECT course_id, manifest_sha256 FROM index_state')
    }
    reindexed = 0
    for course in list_courses(courses_dir):
        manifest_path = course.course_dir / MANIFEST_NAME
        manifest_hash = sha256_file(manifest_path) if manifest_path.is_file() else ''
        if known_hashes.get(course.course_id) == manifest_hash:
            continue
        _index_course(connection, table, course)
        connection.execute(
            'INSERT OR REPLACE INTO index_state(course_id, manifest_sha256) VALUES (?, ?)',
            (course.course_id, manifest_hash),
        )
        reindexed += 1
    logger.info('Поисковый индекс: переиндексировано курсов — %s', reindexed)
    return reindexed


def search_steps(connection: sqlite3.Connection, query: str, limit: int) -> list[SearchRow]:
    """Ищет шаги, содержащие все слова запроса (FTS5 — по началу слова)."""
    words = WORD_PATTERN.findall(query)
    if not words:
        return []
    if find_search_table(connection) == FTS_TABLE:
        return _search_fts(connection, words, limit)
    return _search_like(connection, words, limit)


def find_search_table(connection: sqlite3.Connection) -> str:
    """Имя таблицы поиска, созданной в этой базе: steps_fts или steps_text."""
    row = connection.execute(
        "SELECT name FROM sqlite_master WHERE name = ? AND type = 'table'",
        (FTS_TABLE,),
    ).fetchone()
    return FTS_TABLE if row is not None else FALLBACK_TABLE


def build_step_text(step: dict[str, Any]) -> str:
    """Текст шага для индекса: текст без тегов и шаблоны кода."""
    block = step.get('block') or {}
    parts = [_html_to_text(block.get('text'))]
    options = block.get('options') or {}
    for code in (options.get('code_templates') or {}).values():
        parts.append(str(code or ''))
    return ' '.join(part for part in parts if part)


def _index_course(connection: sqlite3.Connection, table: str, course: CourseArchive) -> None:
    """Заменяет строки индекса одного курса."""
    connection.execute(f'DELETE FROM {table} WHERE course_id = ?', (course.course_id,))
    for lesson in course.lessons:
        for step in lesson['steps']:
            _index_step(connection, table, course, lesson, step)


def _index_step(
    connection: sqlite3.Connection,
    table: str,
    course: CourseArchive,
    lesson: LessonEntry,
    step: StepEntry,
) -> None:
    """Добавляет в индекс один шаг, если у него есть текст."""
    step_json = read_step_json(course, lesson, step)
    if step_json is None:
        return
    body = build_step_text(step_json)
    if not body:
        return
    placeholders = ', '.join('?' for _ in SEARCH_COLUMNS)
    connection.execute(
        f'INSERT INTO {table}({", ".join(SEARCH_COLUMNS)}) VALUES ({placeholders})',
        (course.course_id, lesson['lesson_id'], step['step_id'], step['position'], lesson['title'], body),
    )


def _search_fts(connection: sqlite3.Connection, words: list[str], limit: int) -> list[SearchRow]:
    """Поиск через FTS5 MATCH; каждое слово ищется по началу."""
    fts_query = ' '.join(f'"{word}"*' for word in words)
    rows = connection.execute(
        f'SELECT course_id, lesson_id, step_id, position, title, '
        f"snippet({FTS_TABLE}, 5, '{MARK_START}', '{MARK_END}', '{ELLIPSIS}', {SNIPPET_TOKENS}) AS snippet "
        f'FROM {FTS_TABLE} WHERE {FTS_TABLE} MATCH ? ORDER BY rank LIMIT ?',
        (fts_query, limit),
    ).fetchall()
    return [_build_row(row, str(row['snippet'])) for row in rows]


def _search_like(connection: sqlite3.Connection, words: list[str], limit: int) -> list[SearchRow]:
    """Запасной поиск без FTS5: LIKE по steps_text, каждое слово без учёта регистра.

    lower() в SQLite меняет регистр только у ASCII, а тексты курсов — на кириллице,
    поэтому регистр приводится Python-функцией, зарегистрированной в соединении.
    """
    connection.create_function(CASEFOLD_FUNCTION, 1, _casefold, deterministic=True)
    folded_words = [word.casefold() for word in words]
    conditions = ' AND '.join(f"{CASEFOLD_FUNCTION}(title || ' ' || body) LIKE ?" for _ in folded_words)
    rows = connection.execute(
        f'SELECT course_id, lesson_id, step_id, position, title, body FROM {FALLBACK_TABLE} '
        f'WHERE {conditions} ORDER BY rowid LIMIT ?',
        (*[f'%{word}%' for word in folded_words], limit),
    ).fetchall()
    return [_build_row(row, _build_snippet(str(row['body']), folded_words[0])) for row in rows]


def _build_row(row: sqlite3.Row, snippet: str) -> SearchRow:
    """Строка результата поиска."""
    return SearchRow(
        course_id=int(row['course_id']),
        lesson_id=int(row['lesson_id']),
        step_id=int(row['step_id']),
        position=int(row['position']),
        title=str(row['title']),
        snippet=snippet,
    )


def _build_snippet(body: str, word: str) -> str:
    """Фрагмент текста вокруг первого совпадения с маркерами [[ ]]."""
    index = body.casefold().find(word)
    if index < 0:
        return body[: SNIPPET_RADIUS * 2]
    start = max(index - SNIPPET_RADIUS, 0)
    end = index + len(word)
    prefix = ELLIPSIS if start else ''
    return f'{prefix}{body[start:index]}{MARK_START}{body[index:end]}{MARK_END}{body[end : end + SNIPPET_RADIUS]}'


def _html_to_text(html: Any) -> str:
    """Текст HTML-фрагмента без тегов, пробелы схлопнуты."""
    if not html:
        return ''
    text = BeautifulSoup(str(html), 'html.parser').get_text(' ')
    return ' '.join(text.split())


def _casefold(value: Any) -> str:
    """Приводит текст к нижнему регистру для сравнения (для SQL-функции py_casefold)."""
    return str(value or '').casefold()
