"""Тесты прогресса (раздел 15.10, строка «Прогресс»): экспорт и импорт, объединение по updated_at, копии learning.db."""

import sqlite3
from contextlib import closing
from datetime import date
from pathlib import Path

import pytest

from tests import web_fixtures as archive
from web import learning_store, store
from web.db import (
    PROGRESS_TABLES,
    SCHEMA_VERSION,
    backup_database,
    export_progress,
    import_progress,
    open_db,
    rebuild_search_index,
)

COURSE = archive.COURSE_ID
OLD_TIME = '2025-01-01T00:00:00.000000Z'
NEW_TIME = '2026-01-01T00:00:00.000000Z'
OLD_SCHEMA = (
    'CREATE TABLE progress (step_id INTEGER PRIMARY KEY, course_id INTEGER NOT NULL, lesson_id INTEGER NOT NULL, '
    'done INTEGER NOT NULL DEFAULT 0, updated REAL NOT NULL)',
    'CREATE TABLE notes (step_id INTEGER PRIMARY KEY, course_id INTEGER NOT NULL, text TEXT NOT NULL, '
    'updated REAL NOT NULL)',
    'CREATE TABLE positions (course_id INTEGER PRIMARY KEY, lesson_id INTEGER NOT NULL, step_pos INTEGER NOT NULL, '
    'updated REAL NOT NULL)',
    'CREATE TABLE video_positions (step_id INTEGER PRIMARY KEY, seconds REAL NOT NULL, updated REAL NOT NULL)',
    'CREATE TABLE index_state (course_id INTEGER PRIMARY KEY, stamp TEXT NOT NULL)',
)


def fill_database(db_path: Path) -> None:
    """Заполняет все таблицы прогресса по одной записи."""
    with closing(open_db(db_path)) as connection:
        connection.row_factory = sqlite3.Row
        store.save_step_passed(connection, archive.TEXT_STEP_ID, COURSE, True)
        store.save_step_text(connection, 'notes', archive.TEXT_STEP_ID, COURSE, 'заметка')
        store.save_step_text(connection, 'answers', archive.CODE_STEP_ID, COURSE, 'ответ')
        store.save_video_position(connection, archive.VIDEO_STEP_ID, COURSE, 12.5)
        store.save_last_viewed(connection, COURSE, archive.VIDEO_STEP_ID)
        store.save_step_text(connection, 'code_drafts', archive.CODE_STEP_ID, COURSE, 'print(1)')
        learning_store.save_marks(connection, COURSE, {'rating': 5, 'review': 'отзыв', 'deadline': date(2027, 1, 31)})
        learning_store.save_daily_goal(connection, 7)
        with connection:
            learning_store.add_attempt(connection, archive.CHOICE_STEP_ID, COURSE, 'ответ', is_correct=True)


def build_export(note_text: str, updated_at: str) -> dict[str, object]:
    """Файл экспорта с одной заметкой."""
    note = {'step_id': archive.TEXT_STEP_ID, 'course_id': COURSE, 'text': note_text, 'updated_at': updated_at}
    return {'format': 1, 'exported_at': updated_at, 'tables': {'notes': [note]}}


def read_note(db_path: Path) -> str:
    """Текст заметки к текстовому шагу."""
    with closing(open_db(db_path)) as connection:
        connection.row_factory = sqlite3.Row
        return store.get_step_text(connection, 'notes', archive.TEXT_STEP_ID)[0]


def test_export_then_import_into_empty_db_gives_same_data(tmp_path: Path) -> None:
    """Экспорт и импорт в пустую базу дают те же данные."""
    source = tmp_path / 'source.db'
    target = tmp_path / 'target.db'
    fill_database(source)
    exported = export_progress(source)

    counts = import_progress(target, exported)

    assert export_progress(target)['tables'] == exported['tables']
    assert counts == {'added': len(PROGRESS_TABLES), 'updated': 0, 'skipped': 0}


def test_export_has_format_and_all_progress_tables(tmp_path: Path) -> None:
    """В экспорте есть номер формата и все таблицы прогресса."""
    fill_database(tmp_path / 'learning.db')

    exported = export_progress(tmp_path / 'learning.db')

    assert exported['format'] == 1
    assert 'exported_at' in exported
    assert set(exported['tables']) == set(PROGRESS_TABLES)


def test_import_replaces_record_only_when_newer(tmp_path: Path) -> None:
    """Импорт заменяет запись, только если она новее."""
    db_path = tmp_path / 'learning.db'
    import_progress(db_path, build_export('исходная', OLD_TIME))

    newer_counts = import_progress(db_path, build_export('новее', NEW_TIME))
    older_counts = import_progress(db_path, build_export('старее', OLD_TIME))

    assert newer_counts == {'added': 0, 'updated': 1, 'skipped': 0}
    assert older_counts == {'added': 0, 'updated': 0, 'skipped': 1}
    assert read_note(db_path) == 'новее'


def test_import_keeps_records_missing_in_file(tmp_path: Path) -> None:
    """Записи, которых нет в файле, остаются в базе."""
    db_path = tmp_path / 'learning.db'
    fill_database(db_path)

    import_progress(db_path, {'format': 1, 'exported_at': NEW_TIME, 'tables': {'notes': []}})

    assert read_note(db_path) == 'заметка'
    assert len(export_progress(db_path)['tables']['step_progress']) == 1


def test_import_rejects_unknown_format(tmp_path: Path) -> None:
    """Файл неизвестного формата отклоняется."""
    with pytest.raises(ValueError, match='формат'):
        import_progress(tmp_path / 'learning.db', {'format': 'other', 'tables': {}})


def test_backup_rotation_keeps_last_copies(tmp_path: Path) -> None:
    """Ротация оставляет только последние копии базы."""
    db_path = tmp_path / 'learning.db'
    fill_database(db_path)
    backups_dir = tmp_path / 'backups'
    backups_dir.mkdir()
    for index in range(5):
        (backups_dir / f'learning_20000101-00000{index}.db').write_bytes(b'old')
    unrelated_file = backups_dir / 'progress_20000101-000000.json'
    unrelated_file.write_text('{}', encoding='utf-8')

    copy_path = backup_database(db_path, backups_dir, keep=3)

    remaining = sorted(path.name for path in backups_dir.glob('learning_*.db'))
    assert copy_path is not None
    assert len(remaining) == 3
    assert copy_path.name in remaining
    assert unrelated_file.exists()
    assert read_note(copy_path) == 'заметка'


def test_backup_of_missing_database_returns_none(tmp_path: Path) -> None:
    """Если базы нет, копия не создаётся."""
    assert backup_database(tmp_path / 'absent.db', tmp_path / 'backups', keep=3) is None


def test_open_db_uses_wal_and_schema_version(tmp_path: Path) -> None:
    """База открывается в режиме WAL с текущей версией схемы."""
    with closing(open_db(tmp_path / 'learning.db')) as connection:
        journal_mode = connection.execute('PRAGMA journal_mode').fetchone()[0]
        version = connection.execute('PRAGMA user_version').fetchone()[0]

    assert journal_mode == 'wal'
    assert version == SCHEMA_VERSION


def test_old_schema_is_migrated_without_losing_data(tmp_path: Path) -> None:
    """Старая схема обновляется без потери данных."""
    db_path = tmp_path / 'learning.db'
    with closing(sqlite3.connect(db_path)) as connection, connection:
        for statement in OLD_SCHEMA:
            connection.execute(statement)
        connection.execute('INSERT INTO progress VALUES (?, ?, ?, 1, 1700000000.0)', (5, COURSE, 7))
        connection.execute("INSERT INTO notes VALUES (5, ?, 'старая заметка', 1700000000.0)", (COURSE,))
        connection.execute('INSERT INTO video_positions VALUES (5, 33.0, 1700000000.0)')

    tables = export_progress(db_path)['tables']

    assert tables['step_progress'][0]['passed'] == 1
    assert tables['notes'][0]['text'] == 'старая заметка'
    assert tables['video_positions'][0]['course_id'] == COURSE
    assert tables['step_progress'][0]['updated_at'].startswith('2023-11-14T22:13:20')


def test_search_index_is_rebuilt_only_when_manifest_changes(tmp_path: Path) -> None:
    """Индекс перестраивается только при изменении манифеста."""
    courses_dir = archive.build_archive(tmp_path)
    db_path = tmp_path / 'learning.db'

    first_run = rebuild_search_index(db_path, (courses_dir,))
    second_run = rebuild_search_index(db_path, (courses_dir,))
    manifest_path = courses_dir / archive.COURSE_DIR_NAME / 'manifest.json'
    manifest_path.write_text(manifest_path.read_text(encoding='utf-8') + ' ', encoding='utf-8')
    third_run = rebuild_search_index(db_path, (courses_dir,))

    assert (first_run, second_run, third_run) == (1, 0, 1)
