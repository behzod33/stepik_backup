"""База learning.db: схема, миграции, копии, экспорт и импорт прогресса (разделы 9.5 и 12.1 ТЗ)."""

import logging
import re
import sqlite3
from collections.abc import Callable
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from web.archive import CourseRoots
from web.search import create_search_table, reindex_changed_courses

logger = logging.getLogger(__name__)

SCHEMA_VERSION = 2
EXPORT_FORMAT = 1
BUSY_TIMEOUT_SECONDS = 10
BACKUP_PREFIX = 'learning_'
BACKUP_TIME_FORMAT = '%Y%m%d-%H%M%S'
BACKUP_NAME_PATTERN = re.compile(r'^learning_\d{8}-\d{6}\.db$')
LEGACY_PREFIX = 'legacy_'
# Таблицы сайта до этого ТЗ: переименовываются в legacy_*, данные переносятся по возможности
LEGACY_TABLES = ('progress', 'notes', 'positions', 'video_positions', 'index_state')
LEGACY_SEARCH_TABLE = 'steps_fts'

# Таблицы прогресса: имя → (первичный ключ, столбцы). Поисковый индекс сюда не входит (раздел 12.1)
PROGRESS_TABLES: dict[str, tuple[str, tuple[str, ...]]] = {
    'step_progress': ('step_id', ('step_id', 'course_id', 'passed', 'updated_at')),
    'notes': ('step_id', ('step_id', 'course_id', 'text', 'updated_at')),
    'answers': ('step_id', ('step_id', 'course_id', 'text', 'updated_at')),
    'video_positions': ('step_id', ('step_id', 'course_id', 'seconds', 'updated_at')),
    'last_viewed': ('course_id', ('course_id', 'step_id', 'updated_at')),
    'task_attempts': (
        'attempt_id',
        ('attempt_id', 'step_id', 'course_id', 'answer', 'is_correct', 'updated_at'),
    ),
    'course_marks': (
        'course_id',
        (
            'course_id',
            'is_favorite',
            'is_wishlist',
            'is_archived',
            'rating',
            'review',
            'deadline',
            'updated_at',
        ),
    ),
    'settings': ('name', ('name', 'value', 'updated_at')),
    'code_drafts': ('step_id', ('step_id', 'course_id', 'text', 'updated_at')),
}

SCHEMA_V1 = (
    """CREATE TABLE step_progress (
  step_id INTEGER PRIMARY KEY,
  course_id INTEGER NOT NULL,
  passed INTEGER NOT NULL DEFAULT 0,
  updated_at TEXT NOT NULL
)""",
    """CREATE TABLE notes (
  step_id INTEGER PRIMARY KEY, course_id INTEGER NOT NULL,
  text TEXT NOT NULL, updated_at TEXT NOT NULL
)""",
    """CREATE TABLE answers (
  step_id INTEGER PRIMARY KEY, course_id INTEGER NOT NULL,
  text TEXT NOT NULL, updated_at TEXT NOT NULL
)""",
    """CREATE TABLE video_positions (
  step_id INTEGER PRIMARY KEY, course_id INTEGER NOT NULL,
  seconds REAL NOT NULL, updated_at TEXT NOT NULL
)""",
    """CREATE TABLE last_viewed (
  course_id INTEGER PRIMARY KEY, step_id INTEGER NOT NULL, updated_at TEXT NOT NULL
)""",
    """CREATE TABLE index_state (
  course_id INTEGER PRIMARY KEY, manifest_sha256 TEXT NOT NULL
)""",
)

SCHEMA_V2 = (
    """CREATE TABLE task_attempts (
  attempt_id TEXT PRIMARY KEY, step_id INTEGER NOT NULL, course_id INTEGER NOT NULL,
  answer TEXT NOT NULL, is_correct INTEGER NOT NULL, updated_at TEXT NOT NULL
)""",
    'CREATE INDEX task_attempts_step ON task_attempts(step_id)',
    'CREATE INDEX task_attempts_course ON task_attempts(course_id)',
    """CREATE TABLE course_marks (
  course_id INTEGER PRIMARY KEY,
  is_favorite INTEGER NOT NULL DEFAULT 0,
  is_wishlist INTEGER NOT NULL DEFAULT 0,
  is_archived INTEGER NOT NULL DEFAULT 0,
  rating INTEGER NOT NULL DEFAULT 0,
  review TEXT NOT NULL DEFAULT '',
  deadline TEXT NOT NULL DEFAULT '',
  updated_at TEXT NOT NULL
)""",
    'CREATE TABLE settings (name TEXT PRIMARY KEY, value TEXT NOT NULL, updated_at TEXT NOT NULL)',
    """CREATE TABLE code_drafts (
  step_id INTEGER PRIMARY KEY, course_id INTEGER NOT NULL,
  text TEXT NOT NULL, updated_at TEXT NOT NULL
)""",
)


def open_db(db_path: Path) -> sqlite3.Connection:
    """Открывает learning.db (создаёт папку и файл), включает WAL и применяет миграции схемы."""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    connection = connect_db(db_path)
    connection.execute('PRAGMA journal_mode=WAL')
    _apply_migrations(connection)
    return connection


def connect_db(db_path: Path) -> sqlite3.Connection:
    """Соединение с уже созданной базой (строки как sqlite3.Row, autocommit через with)."""
    connection = sqlite3.connect(db_path, timeout=BUSY_TIMEOUT_SECONDS, check_same_thread=False)
    connection.row_factory = sqlite3.Row
    return connection


def now_iso() -> str:
    """Текущее время UTC в ISO 8601 с микросекундами (для сравнения updated_at при импорте)."""
    return datetime.now(UTC).strftime('%Y-%m-%dT%H:%M:%S.%fZ')


def backup_database(db_path: Path, backups_dir: Path, keep: int) -> Path | None:
    """Копия learning.db через sqlite3 backup API в backups_dir; хранятся keep последних копий.

    Возвращает путь копии или None, если базы ещё нет.
    """
    if not db_path.is_file():
        return None
    backups_dir.mkdir(parents=True, exist_ok=True)
    timestamp = datetime.now(UTC).strftime(BACKUP_TIME_FORMAT)
    target = backups_dir / f'{BACKUP_PREFIX}{timestamp}.db'
    source = sqlite3.connect(db_path)
    destination = sqlite3.connect(target)
    try:
        source.backup(destination)
    finally:
        destination.close()
        source.close()
    _rotate_backups(backups_dir, keep)
    return target


def export_progress(db_path: Path) -> dict[str, Any]:
    """Все таблицы прогресса learning.db, кроме поискового индекса, в виде данных для JSON."""
    tables: dict[str, list[dict[str, Any]]] = {}
    with _open_closing(db_path) as connection:
        for table, (key, columns) in PROGRESS_TABLES.items():
            rows = connection.execute(f'SELECT {", ".join(columns)} FROM {table} ORDER BY {key}').fetchall()
            tables[table] = [dict(row) for row in rows]
    return {'format': EXPORT_FORMAT, 'exported_at': now_iso(), 'tables': tables}


def import_progress(db_path: Path, data: dict[str, Any]) -> dict[str, int]:
    """Объединяет экспорт с базой по первичному ключу: запись заменяется, только если её updated_at позже.

    Записи, которых нет в файле, не удаляются. Возвращает {'added', 'updated', 'skipped'}.
    ValueError — если формат файла неизвестен.
    """
    tables = data.get('tables') if isinstance(data, dict) else None
    is_known_format = isinstance(data, dict) and data.get('format') == EXPORT_FORMAT and isinstance(tables, dict)
    if not is_known_format or not isinstance(tables, dict):
        raise ValueError(f'Неизвестный формат файла прогресса: нужен {{"format": {EXPORT_FORMAT}, "tables": {{...}}}}')
    counts = {'added': 0, 'updated': 0, 'skipped': 0}
    with _open_closing(db_path) as connection, connection:
        for table, rows in tables.items():
            if table not in PROGRESS_TABLES or not isinstance(rows, list):
                logger.warning('Таблица %s из файла прогресса пропущена: неизвестная таблица', table)
                continue
            for row in rows:
                result = _merge_row(connection, table, row)
                counts[result] += 1
    return counts


def rebuild_search_index(db_path: Path, roots: CourseRoots) -> int:
    """Перестраивает поисковый индекс изменившихся курсов. Возвращает число курсов."""
    with _open_closing(db_path) as connection, connection:
        return reindex_changed_courses(connection, roots)


def _open_closing(db_path: Path) -> closing[sqlite3.Connection]:
    """Открывает базу с миграциями; соединение закрывается при выходе из with."""
    return closing(open_db(db_path))


def _apply_migrations(connection: sqlite3.Connection) -> None:
    """Применяет по порядку миграции, номер которых больше PRAGMA user_version."""
    version = int(connection.execute('PRAGMA user_version').fetchone()[0])
    for target_version, migration in enumerate(MIGRATIONS, start=1):
        if target_version <= version:
            continue
        with connection:
            migration(connection)
            connection.execute(f'PRAGMA user_version = {target_version}')
        logger.info('Схема learning.db обновлена до версии %s', target_version)


def _migrate_to_v1(connection: sqlite3.Connection) -> None:
    """Схема раздела 9.5; таблицы прежней версии сайта переименовываются, их данные переносятся."""
    legacy_tables = _rename_legacy_tables(connection)
    for statement in SCHEMA_V1:
        connection.execute(statement)
    create_search_table(connection)
    if legacy_tables:
        _copy_legacy_rows(connection, legacy_tables)


def _migrate_to_v2(connection: sqlite3.Connection) -> None:
    """Попытки, отметки курсов, настройки и черновики кода; прежние таблицы не меняются."""
    for statement in SCHEMA_V2:
        connection.execute(statement)


def _rename_legacy_tables(connection: sqlite3.Connection) -> set[str]:
    """Переименовывает таблицы старой схемы в legacy_* (файлы и данные не удаляются)."""
    existing = _list_tables(connection)
    renamed = set()
    for table in LEGACY_TABLES:
        if table in existing:
            connection.execute(f'ALTER TABLE {table} RENAME TO {LEGACY_PREFIX}{table}')
            renamed.add(table)
    if LEGACY_SEARCH_TABLE in existing:
        # Старый поисковый индекс не содержит данных владельца и строится заново из архива
        connection.execute(f'DROP TABLE {LEGACY_SEARCH_TABLE}')
    return renamed


def _copy_legacy_rows(connection: sqlite3.Connection, legacy_tables: set[str]) -> None:
    """Переносит отметки, заметки и позиции видео из старых таблиц в новую схему."""
    if 'progress' in legacy_tables:
        connection.execute(
            'INSERT OR IGNORE INTO step_progress(step_id, course_id, passed, updated_at) '
            "SELECT step_id, course_id, done, strftime('%Y-%m-%dT%H:%M:%fZ', updated, 'unixepoch') "
            f'FROM {LEGACY_PREFIX}progress',
        )
    if 'notes' in legacy_tables:
        connection.execute(
            'INSERT OR IGNORE INTO notes(step_id, course_id, text, updated_at) '
            "SELECT step_id, course_id, text, strftime('%Y-%m-%dT%H:%M:%fZ', updated, 'unixepoch') "
            f'FROM {LEGACY_PREFIX}notes',
        )
    if 'video_positions' in legacy_tables:
        _copy_legacy_video_positions(connection, legacy_tables)
    # Старая таблица positions хранила урок и номер шага без ID шага — перенести её в last_viewed нельзя
    logger.info('Данные прежней схемы learning.db перенесены, старые таблицы сохранены как legacy_*')


def _copy_legacy_video_positions(connection: sqlite3.Connection, legacy_tables: set[str]) -> None:
    """Позиции видео: course_id берётся из старых отметок или заметок; без него строка не переносится."""
    known_sources = []
    for table in ('progress', 'notes'):
        if table in legacy_tables:
            known_sources.append(f'SELECT step_id, course_id FROM {LEGACY_PREFIX}{table}')
    if not known_sources:
        logger.warning('Позиции видео старой схемы не перенесены: неизвестен курс шага')
        return
    connection.execute(
        'INSERT OR IGNORE INTO video_positions(step_id, course_id, seconds, updated_at) '
        'SELECT video.step_id, known.course_id, video.seconds, '
        "strftime('%Y-%m-%dT%H:%M:%fZ', video.updated, 'unixepoch') "
        f'FROM {LEGACY_PREFIX}video_positions AS video '
        f'JOIN ({" UNION ".join(known_sources)}) AS known ON known.step_id = video.step_id',
    )


def _merge_row(connection: sqlite3.Connection, table: str, row: Any) -> str:
    """Добавляет или обновляет одну запись импорта; возвращает 'added', 'updated' или 'skipped'."""
    key, columns = PROGRESS_TABLES[table]
    has_columns = isinstance(row, dict) and all(column in row for column in columns)
    if not has_columns:
        return 'skipped'
    current = connection.execute(f'SELECT updated_at FROM {table} WHERE {key} = ?', (row[key],)).fetchone()
    if current is not None and not _is_newer(str(row['updated_at']), str(current['updated_at'])):
        return 'skipped'
    placeholders = ', '.join('?' for _ in columns)
    values = [row[column] for column in columns]
    connection.execute(f'INSERT OR REPLACE INTO {table} ({", ".join(columns)}) VALUES ({placeholders})', values)
    return 'added' if current is None else 'updated'


def _is_newer(candidate: str, current: str) -> bool:
    """True, если время candidate позже current (ISO 8601; неразборчивое время считается старым)."""
    candidate_time = _parse_time(candidate)
    current_time = _parse_time(current)
    if candidate_time is None:
        return False
    if current_time is None:
        return True
    return candidate_time > current_time


def _parse_time(value: str) -> datetime | None:
    """Разбирает время ISO 8601; время без зоны считается UTC."""
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=UTC)
    return parsed


def _rotate_backups(backups_dir: Path, keep: int) -> None:
    """Удаляет старые копии learning_*.db сверх keep — единственное разрешённое удаление (раздел 18)."""
    backups = sorted(path for path in backups_dir.iterdir() if BACKUP_NAME_PATTERN.match(path.name))
    for old_backup in backups[: max(len(backups) - keep, 0)]:
        old_backup.unlink()
        logger.info('Удалена старая копия базы %s', old_backup.name)


def _list_tables(connection: sqlite3.Connection) -> set[str]:
    """Имена таблиц базы."""
    rows = connection.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall()
    return {str(row[0]) for row in rows}


MIGRATIONS: list[Callable[[sqlite3.Connection], None]] = [_migrate_to_v1, _migrate_to_v2]
