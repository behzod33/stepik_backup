"""Тесты Git: check_secrets отклоняет секреты, курсы, медиа, большие файлы, JSON API; пути игнорируются."""

import shutil
import subprocess
from pathlib import Path

import pytest

from core.git_guard import find_tracked_paths, find_unignored_paths
from tools import check_secrets

ROOT = Path(__file__).resolve().parents[1]
pytestmark = pytest.mark.skipif(shutil.which('git') is None, reason='git не установлен')


def git(repo: Path, *arguments: str) -> subprocess.CompletedProcess[str]:
    """git во временном репозитории."""
    return subprocess.run(['git', *arguments], cwd=repo, check=False, capture_output=True, text=True)


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    """Временный репозиторий с .gitignore проекта (настройки автора — только локально в нём)."""
    git(tmp_path, 'init', '-q', '-b', 'main')
    git(tmp_path, 'config', 'user.name', 'Test')
    git(tmp_path, 'config', 'user.email', 'test@example.invalid')
    shutil.copy2(ROOT / '.gitignore', tmp_path / '.gitignore')
    return tmp_path


def stage(repo: Path, relative: str, content: bytes, is_forced: bool = False) -> None:
    """Создаёт файл и добавляет его в индекс."""
    path = repo / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    git(repo, 'add', *(['-f'] if is_forced else []), relative)


def check(repo: Path) -> int:
    """Код выхода check_secrets для индекса временного репозитория."""
    return check_secrets.main(['--root', str(repo)])


def test_default_data_paths_are_ignored(repo: Path) -> None:
    """Все пути по умолчанию (раздел 16.3) игнорируются git check-ignore."""
    paths = [
        'courses/1_a/course.json', 'data/learning.db', 'data/api_samples/x.json', 'data/token.json', 'logs/a.log',
        'backups/p.json', 'COURSES.md', 'COURSES.html', 'catalog.json', '.env', 'video.mp4', 'sub.srt', 'a.part',
    ]  # fmt: skip
    for relative in paths:
        stage_path = repo / relative
        stage_path.parent.mkdir(parents=True, exist_ok=True)
        stage_path.write_text('x', encoding='utf-8')

    result = git(repo, 'check-ignore', *paths)

    assert sorted(result.stdout.split()) == sorted(paths)


def test_secret_is_rejected(repo: Path) -> None:
    """Строка client_secret со значением длиннее 16 символов — коммит отклоняется."""
    fake_value = 'z' * 12 + '9' * 12  # собирается в тесте, чтобы сам файл теста не выглядел секретом
    stage(repo, 'settings.py', f'client_secret = "{fake_value}"\n'.encode())

    assert check(repo) == 1


def test_course_file_is_rejected(repo: Path) -> None:
    """Файл из courses/ (добавленный принудительно) — коммит отклоняется."""
    stage(repo, 'courses/1_a/course.json', b'{}', is_forced=True)

    assert check(repo) == 1


def test_media_file_is_rejected(repo: Path) -> None:
    """Медиафайл вне игнорируемых папок — коммит отклоняется."""
    stage(repo, 'docs/demo.webm', b'video', is_forced=True)

    assert check(repo) == 1


def test_large_file_is_rejected(repo: Path) -> None:
    """Файл больше 5 МБ — коммит отклоняется."""
    stage(repo, 'big.bin', b'0' * (5 * 1024 * 1024 + 1))

    assert check(repo) == 1


def test_api_json_outside_fixtures_is_rejected(repo: Path) -> None:
    """JSON со структурой ответа API вне tests/fixtures/ — отклоняется, в tests/fixtures/ — допускается."""
    payload = b'{"meta": {"page": 1}, "steps": [{"id": 1}]}'
    stage(repo, 'samples/steps.json', payload)
    assert check(repo) == 1

    git(repo, 'rm', '-q', '--cached', 'samples/steps.json')
    stage(repo, 'tests/fixtures/steps.json', payload)

    assert check(repo) == 0


def test_clean_commit_passes(repo: Path) -> None:
    """Обычный код без секретов проходит проверку."""
    stage(repo, 'app.py', b'headers = {"Authorization": f"Bearer {token}"}\nrefresh_token = data["refresh_token"]\n')

    assert check(repo) == 0


def test_unignored_data_dir_is_detected(repo: Path) -> None:
    """Папка архива внутри репозитория, не указанная в .gitignore, обнаруживается до начала записи."""
    assert find_unignored_paths(repo, [repo / 'courses', repo / 'data']) == []
    assert find_unignored_paths(repo, [repo / 'my_archive']) == ['my_archive']


def test_tracked_course_file_is_reported(repo: Path) -> None:
    """status видит файлы курсов, уже попавшие в индекс."""
    stage(repo, 'courses/1_a/course.json', b'{}', is_forced=True)

    assert find_tracked_paths(repo, [repo / 'courses']) == ['courses/1_a/course.json']
