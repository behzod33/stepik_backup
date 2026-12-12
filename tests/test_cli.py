"""Тесты CLI: коды выхода раздела 13.4 и проверка объёма загрузки."""

import shutil
from pathlib import Path

import pytest

import commands
import config
import main
from api_client import ApiClient
from auth import AuthError


def shutil_usage(total: int, used: int, free: int) -> object:
    """Результат shutil.disk_usage с заданными числами."""
    return shutil._ntuple_diskusage(total, used, free)


@pytest.fixture(autouse=True)
def isolated_dirs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Логи и архив — во временной папке; Git-проверка папок отключена (временная папка вне репозитория)."""
    monkeypatch.setattr(config, 'LOGS_DIR', tmp_path / 'logs')
    monkeypatch.setattr(config, 'COURSES_DIR', tmp_path / 'courses')
    monkeypatch.setattr(config, 'CATALOG_DIR', tmp_path)
    monkeypatch.setattr(commands, 'check_writable_dirs_ignored', lambda: True)


def test_incompatible_options_exit_2() -> None:
    """--no-media с --video-only — код 2."""
    assert main.main(['backup', '--course-id', '1', '--no-media', '--video-only']) == 2


def test_invalid_video_quality_exits_2() -> None:
    """Неверное качество видео — код 2."""
    assert main.main(['backup', '--course-id', '1', '--video-quality', 'hd']) == 2


def test_config_error_exits_2(monkeypatch: pytest.MonkeyPatch) -> None:
    """Неверное значение в .env — код 2."""
    monkeypatch.setattr(config, 'CONFIG_ERRORS', ['API_RPS=abc: нужно целое число'])

    assert main.main(['status']) == 2


def test_auth_error_exits_3(monkeypatch: pytest.MonkeyPatch) -> None:
    """Ошибка авторизации — код 3."""

    def fail_login(*arguments: object) -> None:
        raise AuthError('нет токена')

    monkeypatch.setattr(commands, 'login', fail_login)

    assert main.main(['auth']) == 3


def test_not_enough_disk_space_exits_4(
    monkeypatch: pytest.MonkeyPatch,
    client: ApiClient,
) -> None:
    """Свободного места меньше объёма + резерва — код 4, загрузка не начинается."""
    monkeypatch.setattr(commands, 'make_client', lambda: client)
    monkeypatch.setattr(commands.shutil, 'disk_usage', lambda path: shutil_usage(total=100, used=90, free=10))

    assert main.main(['backup', '--course-id', '10']) == 4


def test_large_volume_without_confirmation_exits_5(
    monkeypatch: pytest.MonkeyPatch,
    client: ApiClient,
) -> None:
    """Объём больше CONFIRM_DOWNLOAD_GB без --yes — код 5 (остановка S3); с --yes — загрузка идёт."""
    monkeypatch.setattr(commands, 'make_client', lambda: client)
    monkeypatch.setattr(config, 'CONFIRM_DOWNLOAD_GB', 0)
    monkeypatch.setattr(config, 'DISK_RESERVE_GB', 0)

    assert main.main(['backup', '--course-id', '10']) == 5
    assert main.main(['backup', '--course-id', '10', '--yes']) == 0


def test_dry_run_writes_nothing(monkeypatch: pytest.MonkeyPatch, client: ApiClient, tmp_path: Path) -> None:
    """--dry-run: код 0, папка курса не создаётся, медиа не загружаются."""
    monkeypatch.setattr(commands, 'make_client', lambda: client)

    assert main.main(['backup', '--course-id', '10', '--dry-run']) == 0
    assert not (tmp_path / 'courses').exists()


def test_sync_without_terminal_prints_only_with_show_output(
    monkeypatch: pytest.MonkeyPatch, client: ApiClient, capsys: pytest.CaptureFixture[str]
) -> None:
    """Без терминала sync молчит, а с --show-output выводит сводку."""
    monkeypatch.setattr(commands, 'make_client', lambda: client)
    monkeypatch.setattr(main, 'is_interactive', lambda: False)

    assert main.main(['sync']) == 0
    assert capsys.readouterr().out == ''
    assert main.main(['sync', '--show-output']) == 0
    assert 'Итого: курсов 0' in capsys.readouterr().out


def test_courses_sort_and_desc(monkeypatch: pytest.MonkeyPatch, client: ApiClient) -> None:
    """courses передаёт --sort и --desc в сортировку строк внутри групп."""
    calls = []

    def fake_sort_rows(rows: list[dict[str, object]], key: str, descending: bool) -> list[dict[str, object]]:
        calls.append((key, descending))
        return rows

    monkeypatch.setattr(commands, 'make_client', lambda: client)
    monkeypatch.setattr(commands, 'sort_rows', fake_sort_rows)

    assert main.main(['courses']) == 0
    assert main.main(['courses', '--sort', 'title', '--desc']) == 0
    assert calls == [('group', False), ('title', True)]
