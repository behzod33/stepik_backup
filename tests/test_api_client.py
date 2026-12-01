"""Тесты HTTP-клиента: повторы, 429, 401, 403/404, пагинация, батчи, лимит частоты, проба размера (раздел 15.10)."""

from typing import Any

import pytest
import requests

import config
from api_client import ApiClient, ApiError, ForbiddenError, NotFoundError
from auth import AuthError
from tests.conftest import FakeResponse, FakeSession


def build_client(handler: Any, token_calls: list[bool] | None = None) -> tuple[ApiClient, FakeSession, list[float]]:
    """Клиент с обработчиком запросов, журналом пауз и журналом обновлений токена."""
    session = FakeSession(handler)
    sleeps: list[float] = []
    calls = token_calls if token_calls is not None else []

    def token_source(force_refresh: bool) -> str:
        calls.append(force_refresh)
        return 'T2' if any(calls) else 'T1'

    return ApiClient(token_source, lambda: session, sleeps.append), session, sleeps


def test_retry_on_5xx_then_success() -> None:
    """5xx повторяется с паузой, затем успех."""
    responses = [FakeResponse(503, {}), FakeResponse(200, {'ok': 1})]
    client, session, sleeps = build_client(lambda call: responses.pop(0))

    assert client.get_json('x') == {'ok': 1}
    assert len(session.calls) == 2
    assert len([pause for pause in sleeps if pause >= 1]) == 1  # одна пауза backoff, остальные — лимитер API_RPS


def test_retry_on_connection_error_then_success() -> None:
    """Обрыв соединения повторяется."""
    attempts: list[int] = []

    def handler(call: dict[str, Any]) -> FakeResponse:
        attempts.append(1)
        if len(attempts) == 1:
            raise requests.ConnectionError('обрыв')
        return FakeResponse(200, {'ok': 2})

    client, _, _ = build_client(handler)

    assert client.get_json('x') == {'ok': 2}


def test_429_waits_retry_after() -> None:
    """429 — пауза из Retry-After."""
    responses = [FakeResponse(429, {}, headers={'Retry-After': '7'}), FakeResponse(200, {'ok': 1})]
    client, _, sleeps = build_client(lambda call: responses.pop(0))

    client.get_json('x')

    assert 7.0 in sleeps


def test_file_with_long_retry_after_is_not_retried() -> None:
    """Сервер файла просит ждать 6 часов — ошибка сразу, без паузы и повторных запросов."""
    client, session, sleeps = build_client(lambda call: FakeResponse(429, {}, headers={'Retry-After': '21600'}))

    with pytest.raises(ApiError):
        client.probe_size('https://example.com/file.txt')
    with pytest.raises(ApiError):
        client.open_download('https://example.com/file.txt')

    assert len(session.calls) == 2 and sleeps == []


def test_file_with_short_retry_after_is_retried() -> None:
    """Сервер файла просит ждать 60 секунд — пауза и повтор."""
    responses = [FakeResponse(429, {}, headers={'Retry-After': '60'}), FakeResponse(200, {'ok': 1})]
    client, _, sleeps = build_client(lambda call: responses.pop(0))

    client.open_download('https://example.com/file.txt')

    assert 60.0 in sleeps


def test_api_waits_long_retry_after() -> None:
    """Для запросов к API Stepik пауза из Retry-After не ограничена."""
    responses = [FakeResponse(429, {}, headers={'Retry-After': '600'}), FakeResponse(200, {'ok': 1})]
    client, _, sleeps = build_client(lambda call: responses.pop(0))

    client.get_json('x')

    assert 600.0 in sleeps


def test_backoff_gives_up_after_max_retries() -> None:
    """После HTTP_MAX_RETRIES повторов — ошибка."""
    client, session, _ = build_client(lambda call: FakeResponse(503, {}))

    with pytest.raises(ApiError):
        client.get_json('x')
    assert len(session.calls) == config.HTTP_MAX_RETRIES + 1


def test_401_refreshes_token_and_retries_once() -> None:
    """401 → обновление токена и один повтор."""
    token_calls: list[bool] = []

    def handler(call: dict[str, Any]) -> FakeResponse:
        is_fresh = call['headers'].get('Authorization') == 'Bearer T2'
        return FakeResponse(200, {'ok': 1}) if is_fresh else FakeResponse(401, {})

    client, _, _ = build_client(handler, token_calls)

    assert client.get_json('x') == {'ok': 1}
    assert True in token_calls


def test_second_401_is_auth_error() -> None:
    """Повторный 401 — ошибка авторизации (код выхода 3)."""
    client, session, _ = build_client(lambda call: FakeResponse(401, {}))

    with pytest.raises(AuthError):
        client.get_json('x')
    assert len(session.calls) == 2


@pytest.mark.parametrize(('status', 'error_type'), [(403, ForbiddenError), (404, NotFoundError)])
def test_403_and_404_are_not_retried(status: int, error_type: type[ApiError]) -> None:
    """403 и 404 не повторяются."""
    client, session, _ = build_client(lambda call: FakeResponse(status, {}))

    with pytest.raises(error_type):
        client.get_json('x')
    assert len(session.calls) == 1


def test_pagination_follows_has_next() -> None:
    """Страницы запрашиваются, пока meta.has_next."""

    def handler(call: dict[str, Any]) -> FakeResponse:
        page = int(dict(call['query'])['page'])
        return FakeResponse(200, {'meta': {'has_next': page < 3}, 'items': [{'id': page}]})

    client, _, _ = build_client(handler)

    assert [item['id'] for item in client.paginate('items')] == [1, 2, 3]


def test_ids_are_requested_in_batches_of_100() -> None:
    """250 ID — три запроса (100 + 100 + 50), порядок сохраняется."""

    def handler(call: dict[str, Any]) -> FakeResponse:
        ids = [int(value) for key, value in call['query'] if key == 'ids[]']
        return FakeResponse(200, {'steps': [{'id': item} for item in reversed(ids)]})

    client, session, _ = build_client(handler)
    wanted = list(range(250, 0, -1))

    assert [item['id'] for item in client.get_by_ids('steps', wanted)] == wanted
    assert len(session.calls) == 3


def test_rate_limit_spaces_api_requests(monkeypatch: pytest.MonkeyPatch) -> None:
    """Не больше API_RPS запросов в секунду: паузы между запросами к API."""
    monkeypatch.setattr(config, 'API_RPS', 4)
    now = [0.0]
    sleeps: list[float] = []

    def sleep(seconds: float) -> None:
        sleeps.append(seconds)
        now[0] += seconds

    session = FakeSession(lambda call: FakeResponse(200, {}))
    client = ApiClient(None, lambda: session, sleep, lambda: now[0])
    for _ in range(3):
        client.get_json('x')

    assert sleeps == [0.25, 0.25]


def test_probe_size_falls_back_to_range_get_when_head_is_405() -> None:
    """CDN отвечает на HEAD 405 — размер берётся из Content-Range ответа на GET bytes=0-0."""

    def handler(call: dict[str, Any]) -> FakeResponse:
        if call['method'] == 'HEAD':
            return FakeResponse(405)
        return FakeResponse(206, body=b'x', headers={'Content-Range': 'bytes 0-0/12345', 'ETag': '"e"'})

    client, _, _ = build_client(handler)

    assert client.probe_size('https://cdn.stepik.net/v.mp4') == {'size': 12345, 'etag': '"e"', 'last_modified': None}


def test_token_is_sent_only_to_stepik_host() -> None:
    """Заголовок Authorization не уходит на CDN и сторонние сайты."""
    client, session, _ = build_client(lambda call: FakeResponse(200, body=b'x'))

    client.open_download('https://example.com/file.pdf').close()
    client.open_download('https://stepik.org/media/file.pdf').close()

    assert 'Authorization' not in session.calls[0]['headers']
    assert session.calls[1]['headers']['Authorization'] == 'Bearer T1'
