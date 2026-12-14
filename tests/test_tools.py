"""Тесты страницы «Команды»: сборка аргументов, доступ только с этого компьютера, запуск процессов."""

import sys
import time
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

import config
import main
import stepik_explorer
from web.app import create_app
from web.command_builder import (
    COMMANDS,
    EXPLORER_SCRIPT,
    KIND_FLAG,
    KIND_PROGRESS_FILE,
    KIND_QUALITY,
    CommandError,
    CommandParam,
    CommandSpec,
    ParamValues,
    build_command,
)
from web.jobs import JobBusyError, JobState, get_job_snapshot, start_job, stop_job

FETCH_HEADERS = {'X-Requested-With': 'fetch'}
LOCAL_CLIENT = ('127.0.0.1', 50000)
LOCAL_URL = 'http://127.0.0.1:8000'
WAIT_SECONDS = 10
PREFIX_LENGTH = 5
PROGRESS_FILE = 'progress_20260101-000000.json'


def make_site(root: Path, base_url: str = LOCAL_URL, address: tuple[str, int] = LOCAL_CLIENT) -> TestClient:
    """Сайт с пустым архивом; address — адрес, с которого пришёл запрос."""
    app = create_app(root / 'courses', root / 'data', root)
    return TestClient(app, base_url=base_url, client=address)


def wait_for_job(state: JobState) -> dict[str, Any]:
    """Ждёт завершения команды."""
    deadline = time.monotonic() + WAIT_SECONDS
    while time.monotonic() < deadline:
        snapshot = get_job_snapshot(state)
        if not snapshot['is_running']:
            return snapshot
        time.sleep(0.02)
    raise AssertionError('Команда не завершилась вовремя')


def make_value(param: CommandParam) -> str | bool:
    """Допустимое значение параметра любого вида."""
    if param.kind == KIND_FLAG:
        return True
    if param.kind == KIND_PROGRESS_FILE:
        return PROGRESS_FILE
    if param.kind == KIND_QUALITY:
        return '720p'
    return param.choices[0] if param.choices else '10'


@pytest.mark.parametrize('spec', COMMANDS, ids=lambda spec: spec.key)
def test_every_command_is_accepted_by_cli(spec: CommandSpec, tmp_path: Path) -> None:
    """Аргументы каждой команды со всеми параметрами понимает её настоящий парсер."""
    (tmp_path / PROGRESS_FILE).write_text('{}', encoding='utf-8')
    values: ParamValues = {param.name: make_value(param) for param in spec.params}

    command = build_command(spec.key, values, tmp_path)

    parser = stepik_explorer.build_parser() if spec.script == EXPLORER_SCRIPT else main.build_parser()
    assert command[:4] == [sys.executable, '-X', 'utf8', '-u']
    assert parser.parse_args(command[PREFIX_LENGTH:]).command == spec.arguments[0]


def test_every_cli_command_is_on_page() -> None:
    """На странице есть все команды main.py, кроме serve, check (синоним catalog) и import-course (нужен путь)."""
    page_commands = {spec.arguments[0] for spec in COMMANDS if spec.script != EXPLORER_SCRIPT}
    choices: set[str] = set()
    for action in main.build_parser()._actions:
        if action.dest == 'command':
            choices = set(action.choices or ())

    assert choices - page_commands == {'serve', 'check', 'import-course'}


def test_text_starting_with_dash_is_not_option(tmp_path: Path) -> None:
    """Запрос с дефиса остаётся текстом запроса."""
    command = build_command('search', {'query': '--limit=99'}, tmp_path)

    args = stepik_explorer.build_parser().parse_args(command[PREFIX_LENGTH:])
    assert args.query == '--limit=99' and args.limit == stepik_explorer.DEFAULT_LIMIT


@pytest.mark.parametrize(
    ('key', 'values'),
    [
        ('serve', {}),
        ('status', {'unknown': 'x'}),
        ('backup', {}),
        ('backup', {'course_ids': '10 --force'}),
        ('backup', {'course_ids': '10', 'video_quality': '--force'}),
        ('backup', {'course_ids': '10', 'force': 'false'}),
        ('card', {'course_ids': '10 11'}),
        ('courses', {'scope': 'other'}),
        ('courses', {'sort': 'name'}),
        ('search', {'query': 'a\nb'}),
        ('import-progress', {'file': '../learning.json'}),
    ],
)
def test_wrong_command_or_value_is_rejected(key: str, values: ParamValues, tmp_path: Path) -> None:
    """Неизвестная команда, лишний параметр и недопустимые значения отклоняются."""
    with pytest.raises(CommandError):
        build_command(key, values, tmp_path)


def test_job_keeps_output_exit_code_and_masks_secret(tmp_path: Path) -> None:
    """Вывод в UTF-8 и код выхода сохраняются, секрет скрыт."""
    state = JobState(secret='top-secret-value')
    script = "print('Привет top-secret-value'); raise SystemExit(3)"

    start_job(state, 'test', [sys.executable, '-X', 'utf8', '-c', script], tmp_path)

    snapshot = wait_for_job(state)
    assert snapshot['exit_code'] == 3 and snapshot['output'] == 'Привет ***'


def test_only_one_job_runs_and_it_can_be_stopped(tmp_path: Path) -> None:
    """Вторая команда не запускается, пока работает первая; первую можно остановить."""
    state = JobState()
    command = [sys.executable, '-c', 'import time; time.sleep(60)']
    start_job(state, 'first', command, tmp_path)

    with pytest.raises(JobBusyError):
        start_job(state, 'second', command, tmp_path)

    assert stop_job(state) is True
    snapshot = wait_for_job(state)
    assert snapshot['is_stopped'] is True and snapshot['title'] == 'first'
    assert stop_job(state) is False


def test_tools_page_opens_locally(tmp_path: Path) -> None:
    """Страница открывается локально и содержит форму каждой команды."""
    response = make_site(tmp_path).get('/tools')

    assert response.status_code == 200
    assert response.text.count('<form class="tool"') == len(COMMANDS)


@pytest.mark.parametrize(
    ('base_url', 'address'),
    [(LOCAL_URL, ('192.168.1.5', 50000)), ('http://evil.example:8000', LOCAL_CLIENT)],
)
def test_tools_are_closed_for_other_devices_and_hosts(tmp_path: Path, base_url: str, address: tuple[str, int]) -> None:
    """Запрос с другого устройства или с чужим Host — 403 на всех маршрутах."""
    site = make_site(tmp_path, base_url, address)
    body = {'command': 'status', 'values': {}}

    assert site.get('/tools').status_code == 403
    assert site.get('/api/tools/job').status_code == 403
    assert site.post('/api/tools/run', json=body, headers=FETCH_HEADERS).status_code == 403
    assert site.post('/api/tools/stop', headers=FETCH_HEADERS).status_code == 403


def test_run_requires_fetch_header_and_known_command(tmp_path: Path) -> None:
    """Без X-Requested-With — 403, неизвестная команда — 422, остановка без команды — 409."""
    site = make_site(tmp_path)
    body = {'command': 'serve', 'values': {}}

    assert site.post('/api/tools/run', json=body).status_code == 403
    assert site.post('/api/tools/run', json=body, headers=FETCH_HEADERS).status_code == 422
    assert site.post('/api/tools/stop', headers=FETCH_HEADERS).status_code == 409


def test_run_starts_process_in_project_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Маршрут запускает собранную команду в корне проекта и отдаёт её вывод."""
    script = 'import os; print(os.getcwd())'
    monkeypatch.setattr('web.routes.tools.build_command', lambda *arguments: [sys.executable, '-c', script])
    site = make_site(tmp_path)

    response = site.post('/api/tools/run', json={'command': 'status'}, headers=FETCH_HEADERS)

    assert response.status_code == 200
    app: Any = site.app
    assert wait_for_job(app.state.job_state)['output'] == str(config.PROJECT_ROOT)
