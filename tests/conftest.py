"""Общие фикстуры тестов: синтетический Stepik API и CDN в памяти (только для тестов, раздел 15.11 ТЗ)."""

import copy
import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlparse

import pytest
import requests

import config
from api_client import ApiClient
from core.options import BackupOptions
from core.sync_service import execute_plan, prepare_course

FIXTURE_PATH = Path(__file__).parent / 'fixtures' / 'stepik_api.json'
CDN_HOST = 'cdn.stepik.net'
VIDEO_720_URL = 'https://cdn.stepik.net/v/720.mp4'
SUBTITLE_TEXT = '1\n00:00:01,500 --> 00:00:03,000\nПривет\n'
FILES = {
    'https://stepik.org/media/pic.png': b'PNGDATA',
    'https://stepik.org/media/cover.png': b'COVER',
    'https://stepik.org/media/attachments/lesson/500/data.csv': b'a,b\n1,2\n',
    'https://cdn.stepik.net/v/1080.mp4': b'V1080' * 4000,
    VIDEO_720_URL: b'V720-' * 3000,
    'https://cdn.stepik.net/v/360.mp4': b'V360-' * 1000,
    'https://cdn.stepik.net/t.jpg': b'THUMB',
    'https://stepik.org/media/subtitles/42_ru.srt': SUBTITLE_TEXT.encode(),
}


class FakeResponse:
    """Минимальная замена requests.Response."""

    def __init__(
        self,
        status_code: int,
        payload: Any = None,
        body: bytes = b'',
        headers: dict[str, str] | None = None,
    ) -> None:
        """Ответ с JSON (payload) или телом (body)."""
        self.status_code = status_code
        self._payload = payload
        self.content = body if payload is None else json.dumps(payload).encode()
        self.headers = headers or {}

    def json(self) -> Any:
        """Тело как JSON."""
        if self._payload is None:
            raise ValueError('нет JSON')
        return self._payload

    def iter_content(self, chunk_size: int = 1024) -> Iterator[bytes]:
        """Тело блоками."""
        for start in range(0, len(self.content), chunk_size):
            yield self.content[start : start + chunk_size]

    def close(self) -> None:
        """Ничего не делает."""


class FakeSession(requests.Session):
    """Замена requests.Session: передаёт запросы обработчику и запоминает их (сеть не используется)."""

    def __init__(self, handler: Any) -> None:
        """handler(call) → FakeResponse."""
        super().__init__()
        self.handler = handler
        self.calls: list[dict[str, Any]] = []

    def request(self, method: str | bytes, url: str | bytes, *args: Any, **kwargs: Any) -> Any:
        """Записывает вызов и возвращает ответ обработчика."""
        method, url = str(method), str(url)
        query = parse_qsl(urlparse(url).query)
        params = kwargs.get('params')
        if isinstance(params, dict):
            query += [(key, str(value)) for key, value in params.items()]
        elif params:
            query += [(key, str(value)) for key, value in params]
        call = {
            'method': method,
            'url': url.split('?')[0],
            'query': query,
            'headers': kwargs.get('headers') or {},
            'json': kwargs.get('json'),
        }
        self.calls.append(call)
        return self.handler(call)


class FakeStepik:
    """Синтетический Stepik: API по фикстуре tests/fixtures/stepik_api.json и файлы CDN."""

    def __init__(self) -> None:
        """Загружает копию фикстуры."""
        self.data = copy.deepcopy(json.loads(FIXTURE_PATH.read_text(encoding='utf-8')))
        self.files = dict(FILES)
        self.denied_urls: set[str] = set()
        self.truncate_once: dict[str, int] = {}
        self.ignore_range = False
        self.posted: list[dict[str, Any]] = []
        self.session = FakeSession(self.handle)

    def media_downloads(self) -> list[dict[str, Any]]:
        """GET-запросы к файлам, кроме проб размера Range: bytes=0-0."""
        downloads = []
        for call in self.media_requests():
            is_size_probe = call['headers'].get('Range') == 'bytes=0-0'
            if call['method'] == 'GET' and not is_size_probe:
                downloads.append(call)
        return downloads

    def media_requests(self) -> list[dict[str, Any]]:
        """Любые запросы к файлам (включая HEAD и пробы размера)."""
        return [call for call in self.session.calls if call['url'] in self.files]

    def handle(self, call: dict[str, Any]) -> FakeResponse:
        """Ответ на запрос к API или к файлу."""
        if call['url'] in self.files:
            return self._file_response(call)
        return self._api_response(call)

    def _file_response(self, call: dict[str, Any]) -> FakeResponse:
        url = call['url']
        if url in self.denied_urls:
            return FakeResponse(403, {'detail': 'forbidden'})
        body = self.files[url]
        headers = {'ETag': f'"{len(body)}"', 'Content-Type': 'application/octet-stream'}
        if call['method'] == 'HEAD':
            if urlparse(url).hostname == CDN_HOST:
                return FakeResponse(405)  # как у настоящего CDN Stepik (docs/DECISIONS.md)
            return FakeResponse(200, headers={**headers, 'Content-Length': str(len(body))})
        range_header = call['headers'].get('Range')
        if range_header and not self.ignore_range:
            return _range_response(body, range_header, headers)
        cut = self.truncate_once.pop(url, None)
        sent = body if cut is None else body[:cut]
        return FakeResponse(200, body=sent, headers={**headers, 'Content-Length': str(len(body))})

    def _api_response(self, call: dict[str, Any]) -> FakeResponse:
        path = urlparse(call['url']).path.removeprefix('/api/').strip('/')
        if call['method'] == 'POST':
            self.posted.append({'path': path, 'json': call.get('json')})
            return FakeResponse(201, {'views': [call.get('json', {}).get('view', {})]})
        query = dict(call['query'])
        ids = [value for key, value in call['query'] if key == 'ids[]']
        meta = {'page': 1, 'has_next': False, 'has_previous': False}
        special = {
            'stepics/1': {'profiles': [self.data['profile']]},
            'user-courses': {'meta': meta, 'user-courses': self.data['user_courses']},
            'attachments': {'meta': meta, 'attachments': []},
        }
        if path in special:
            return FakeResponse(200, special[path])
        if path in ('attempts', 'submissions'):
            items = [item for item in self.data[path] if str(item.get('step')) == query.get('step')]
            return FakeResponse(200, {'meta': meta, path: items})
        name, _, object_id = path.partition('/')
        table = self.data.get(name)
        if not isinstance(table, dict):
            return FakeResponse(404, {'detail': 'not found'})
        if name == 'courses' and 'teacher' in query:
            return FakeResponse(200, {'meta': meta, 'courses': []})
        is_search = name == 'courses' and 'search' in query
        wanted = [object_id] if object_id else ids
        if is_search:
            wanted = list(table)
        return FakeResponse(200, {'meta': meta, name: [table[item] for item in wanted if item in table]})


def _range_response(body: bytes, range_header: str, headers: dict[str, str]) -> FakeResponse:
    start_text, _, end_text = range_header.split('=')[1].partition('-')
    start = int(start_text)
    end = int(end_text) if end_text else len(body) - 1
    if start >= len(body):
        return FakeResponse(416)
    part = body[start : end + 1]
    content_range = f'bytes {start}-{start + len(part) - 1}/{len(body)}'
    range_headers = {**headers, 'Content-Length': str(len(part)), 'Content-Range': content_range}
    return FakeResponse(206, body=part, headers=range_headers)


@pytest.fixture(autouse=True)
def fast_config(monkeypatch: pytest.MonkeyPatch) -> None:
    """Настройки для тестов: без пауз лимитера, мало повторов, синтетический адрес API."""
    monkeypatch.setattr(config, 'API_RPS', 50)
    monkeypatch.setattr(config, 'HTTP_MAX_RETRIES', 2)
    monkeypatch.setattr(config, 'DOWNLOAD_WORKERS', 2)
    monkeypatch.setattr(config, 'STEPIK_API_BASE', 'https://stepik.org')
    monkeypatch.setattr(config, 'MAX_MEDIA_MB', 200)
    monkeypatch.setattr(config, 'MAX_VIDEO_MB', 0)


@pytest.fixture
def fake_stepik() -> FakeStepik:
    """Свежая копия синтетического Stepik."""
    return FakeStepik()


@pytest.fixture
def client(fake_stepik: FakeStepik) -> ApiClient:
    """Клиент API поверх синтетического Stepik, без реального сна."""
    return ApiClient(lambda force_refresh: 'test-token', lambda: fake_stepik.session, lambda seconds: None)


@pytest.fixture
def courses_dir(tmp_path: Path) -> Path:
    """Папка архива во временной директории."""
    return tmp_path / 'courses'


def run_backup(client: ApiClient, courses_dir: Path, options: BackupOptions | None = None) -> dict[str, Any]:
    """План и выполнение копии курса 10; возвращает отчёт курса."""
    plan = prepare_course(client, 10, options or BackupOptions(), courses_dir)
    return execute_plan(client, plan, options or BackupOptions(), user_id=77)


def course_dir_of(courses_dir: Path) -> Path:
    """Папка тестового курса."""
    return courses_dir / '10_testovyy-kurs'
