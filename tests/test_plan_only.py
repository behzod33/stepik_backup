"""Тесты backup --plan-only: сохраняется план курса без уроков и файлов (раздел 13.2 ТЗ)."""

from pathlib import Path

import pytest

import commands
import config
import main
from api_client import ApiClient
from tests.conftest import FakeStepik, course_dir_of, run_backup
from utils import read_json

PLAN_COMMAND = ['backup', '--course-id', '10', '--plan-only']


@pytest.fixture(autouse=True)
def isolated_cli(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, client: ApiClient) -> None:
    """Команды работают с временными папками и синтетическим Stepik."""
    monkeypatch.setattr(config, 'LOGS_DIR', tmp_path / 'logs')
    monkeypatch.setattr(config, 'COURSES_DIR', tmp_path / 'courses')
    monkeypatch.setattr(config, 'CATALOG_DIR', tmp_path)
    monkeypatch.setattr(config, 'DISK_RESERVE_GB', 0)
    monkeypatch.setattr(commands, 'check_writable_dirs_ignored', lambda: True)
    monkeypatch.setattr(commands, 'make_client', lambda: client)


def read_files(folder: Path) -> dict[str, bytes]:
    """Содержимое всех файлов папки."""
    return {path.relative_to(folder).as_posix(): path.read_bytes() for path in folder.rglob('*') if path.is_file()}


def test_saves_only_plan_and_marks_closed_lesson(courses_dir: Path, fake_stepik: FakeStepik) -> None:
    """Созданы только два файла, закрытый урок отмечен, шаги и медиа не запрашивались."""
    fake_stepik.data['lessons']['500']['steps'] = []

    assert main.main(PLAN_COMMAND) == 0

    course_dir = course_dir_of(courses_dir)
    assert set(read_files(course_dir)) == {'syllabus.json', 'README.md'}
    sections = read_json(course_dir / 'syllabus.json')['sections']
    lessons = [lesson for section in sections for lesson in section['lessons']]
    assert {lesson['lesson_id']: lesson['is_open'] for lesson in lessons}[500] is False
    assert ' — закрыт' in (course_dir / 'README.md').read_text(encoding='utf-8')
    assert fake_stepik.media_requests() == []
    assert not [call for call in fake_stepik.session.calls if call['url'].endswith('/api/steps')]


def test_dry_run_writes_nothing(courses_dir: Path) -> None:
    """--dry-run показывает план, но папку курса не создаёт."""
    assert main.main([*PLAN_COMMAND, '--dry-run']) == 0
    assert not courses_dir.exists()


def test_existing_copy_is_not_changed(client: ApiClient, courses_dir: Path) -> None:
    """Полная копия курса остаётся прежней."""
    run_backup(client, courses_dir)
    before = read_files(course_dir_of(courses_dir))

    assert main.main(PLAN_COMMAND) == 0
    assert read_files(course_dir_of(courses_dir)) == before


def test_plan_is_not_treated_as_copy(courses_dir: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """sync, verify и оценка backup не превращают план в копию; status называет его планом."""
    main.main(PLAN_COMMAND)
    before = read_files(course_dir_of(courses_dir))

    assert main.main(['sync', '--show-output']) == 0
    assert main.main(['verify', '--rebuild-manifest']) == 0
    assert main.main(['backup', '--course-id', '10', '--dry-run']) == 0
    assert read_files(course_dir_of(courses_dir)) == before
    capsys.readouterr()
    assert main.main(['status']) == 0
    assert 'сохранён только план' in capsys.readouterr().out


def test_full_backup_after_plan(courses_dir: Path, client: ApiClient, tmp_path: Path) -> None:
    """Обычный backup после плана даёт ту же копию, что и без него."""
    main.main(PLAN_COMMAND)
    assert main.main(['backup', '--course-id', '10', '--video-quality', '720']) == 0

    run_backup(client, tmp_path / 'clean')
    with_plan, clean = read_files(course_dir_of(courses_dir)), read_files(course_dir_of(tmp_path / 'clean'))
    assert set(with_plan) == set(clean)
    assert with_plan['syllabus.json'] == clean['syllabus.json'] and with_plan['README.md'] == clean['README.md']


def test_unknown_course_does_not_stop_others(courses_dir: Path) -> None:
    """Недоступный курс — код 1, план остальных сохраняется."""
    assert main.main(['backup', '--course-id', '999', '--course-id', '10', '--plan-only']) == 1
    assert (course_dir_of(courses_dir) / 'syllabus.json').is_file()


@pytest.mark.parametrize('option', [['--no-video'], ['--force'], ['--format', 'json'], ['--video-quality', '720']])
def test_download_options_are_rejected(option: list[str]) -> None:
    """С опциями загрузки — код 2."""
    assert main.main([*PLAN_COMMAND, *option]) == 2
