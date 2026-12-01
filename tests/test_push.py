"""Тесты отправки офлайн-прогресса: просмотры только для теории и видео, задания — списком (docs/DECISIONS.md)."""

from pathlib import Path

from api_client import ApiClient
from core.push_service import fetch_locally_passed, push_course_progress
from storage.manifest import load_manifest
from tests.conftest import FakeStepik, course_dir_of, run_backup
from web.db import now_iso, open_db


def mark_passed(db_path: Path, step_ids: list[int]) -> None:
    """Отмечает шаги «Пройдено» в базе локального сайта."""
    connection = open_db(db_path)
    for step_id in step_ids:
        connection.execute(
            'INSERT OR REPLACE INTO step_progress(step_id, course_id, passed, updated_at) VALUES (?, 10, 1, ?)',
            (step_id, now_iso()),
        )
    connection.commit()
    connection.close()


def test_push_sends_views_only_for_theory_steps(
    client: ApiClient,
    courses_dir: Path,
    fake_stepik: FakeStepik,
    tmp_path: Path,
) -> None:
    """Текст и видео — POST /api/views с assignment; задание с кодом — только в списке, без отправки."""
    run_backup(client, courses_dir)
    db_path = tmp_path / 'learning.db'
    mark_passed(db_path, [5000, 5001, 5002])

    result = push_course_progress(client, course_dir_of(courses_dir), fetch_locally_passed(db_path))

    views = [item['json']['view'] for item in fake_stepik.posted if item['path'] == 'views']
    assert views == [{'assignment': 9000, 'step': 5000}, {'assignment': 9002, 'step': 5002}]
    assert result.sent == [5000, 5002]
    assert [task['step_id'] for task in result.tasks] == [5001]
    manifest = load_manifest(course_dir_of(courses_dir)) or {}
    assert manifest['steps']['5000']['progress_snapshot']['is_passed'] is True


def test_push_dry_run_sends_nothing(
    client: ApiClient, courses_dir: Path, fake_stepik: FakeStepik, tmp_path: Path
) -> None:
    """--dry-run: только план, POST-запросов нет."""
    run_backup(client, courses_dir)
    db_path = tmp_path / 'learning.db'
    mark_passed(db_path, [5000])

    result = push_course_progress(None, course_dir_of(courses_dir), fetch_locally_passed(db_path))

    assert result.planned == [5000] and result.sent == []
    assert fake_stepik.posted == []


def test_push_skips_steps_already_passed_on_stepik(
    client: ApiClient,
    courses_dir: Path,
    fake_stepik: FakeStepik,
    tmp_path: Path,
) -> None:
    """Шаг уже пройден на Stepik — повторно не отправляется."""
    fake_stepik.data['progresses']['77-5000']['is_passed'] = True
    run_backup(client, courses_dir)
    db_path = tmp_path / 'learning.db'
    mark_passed(db_path, [5000])

    result = push_course_progress(client, course_dir_of(courses_dir), fetch_locally_passed(db_path))

    assert result.already_passed == 1 and fake_stepik.posted == []


def test_missing_database_means_nothing_to_push(tmp_path: Path) -> None:
    """Сайт ещё не запускался — отмеченных шагов нет."""
    assert fetch_locally_passed(tmp_path / 'absent.db') == set()
