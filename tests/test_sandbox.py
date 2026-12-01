"""Тесты изоляции Python в браузере (раздел 9.8 ТЗ)."""

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import config
from tests import web_fixtures as archive
from web.app import CONTENT_SECURITY_POLICY, create_app


@pytest.fixture
def client(tmp_path: Path) -> TestClient:
    """Клиент сайта с синтетическим архивом."""
    archive.build_archive(tmp_path)
    app = create_app(tmp_path / 'courses', tmp_path / 'data', tmp_path)
    return TestClient(app, base_url='http://127.0.0.1')


def test_python_sandbox_is_isolated_from_site_api(client: TestClient) -> None:
    """У фрейма пустой origin, и он может загружать только файлы Pyodide."""
    response = client.get('/sandbox/python')
    rules = dict(rule.split(' ', 1) for rule in response.headers['content-security-policy'].split('; '))

    assert rules['sandbox'] == 'allow-scripts'
    assert rules['default-src'] == "'none'"
    assert rules['connect-src'] == 'http://127.0.0.1/static/vendor/pyodide/'
    assert "'unsafe-eval'" not in rules['script-src']
    assert "'unsafe-inline'" not in rules['script-src']


def test_only_public_python_files_are_shared_with_sandbox(client: TestClient) -> None:
    """Чужому origin доступны только файлы Pyodide и поток; у остальных страниц прежний CSP."""
    shared = ['/static/js/python-worker.js', '/static/vendor/pyodide/pyodide.mjs']
    private = ['/', '/api/courses', '/static/js/app.js', '/sandbox/python']

    assert [client.get(url).headers.get('access-control-allow-origin') for url in shared] == ['*', '*']
    assert [client.get(url).headers.get('access-control-allow-origin') for url in private] == [None] * 4
    assert client.get('/').headers['content-security-policy'] == CONTENT_SECURITY_POLICY


@pytest.mark.parametrize('host', ['evil.com; script-src *', 'a b', "x'y"])
def test_wrong_host_cannot_change_sandbox_policy(client: TestClient, host: str) -> None:
    """Через адрес сайта нельзя добавить в CSP свои правила."""
    response = client.get('/sandbox/python', headers={'Host': host})

    assert response.status_code == 400 or 'script-src *' not in response.headers['content-security-policy']


def test_python_can_be_turned_off(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    """С PYODIDE_ENABLED=false нет ни редактора, ни песочницы."""
    monkeypatch.setattr(config, 'PYODIDE_ENABLED', False)
    page = client.get(f'/course/{archive.COURSE_ID}/lesson/{archive.LESSON_TWO_ID}/step/1').text

    assert client.get('/sandbox/python').status_code == 404
    assert 'python-runner' not in page


def test_downloaded_python_task_can_be_run(client: TestClient) -> None:
    """У скачанного задания с шаблоном Python есть редактор."""
    page = client.get(f'/course/{archive.COURSE_ID}/lesson/{archive.LESSON_TWO_ID}/step/1').text

    assert 'id="python-runner"' in page
    assert 'a, b = map(int, input().split())' in page
