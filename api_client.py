"""HTTP-клиент официального Stepik API: повторы, лимит частоты, пагинация, батчи ID (раздел 4 ТЗ)."""

import logging
import random
import threading
import time
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field
from http import HTTPStatus
from typing import Any
from urllib.parse import urlparse

import requests

import config
from auth import AuthError, TokenSource
from utils import chunked

logger = logging.getLogger(__name__)

IDS_BATCH_SIZE = 100
MAX_PAGES = 1000
MAX_BACKOFF_SECONDS = 60
RETRY_STATUSES = frozenset([429, 500, 502, 503, 504])


@dataclass(frozen=True)
class RequestSpec:
    """Параметры одного HTTP-запроса."""

    method: str
    url: str
    params: Any = None
    headers: dict[str, str] = field(default_factory=dict)
    is_stream: bool = False
    is_api: bool = False
    json_body: dict[str, Any] | None = None


class ApiError(RuntimeError):
    """Ошибка запроса к API; status — HTTP-код (None для сетевой ошибки)."""

    def __init__(self, message: str, status: int | None = None) -> None:
        """Запоминает сообщение и HTTP-код."""
        super().__init__(message)
        self.status = status


class ForbiddenError(ApiError):
    """HTTP 403: нет доступа (платный или закрытый контент)."""


class NotFoundError(ApiError):
    """HTTP 404."""


class ApiClient:
    """Клиент Stepik API: сессия на поток, токен, общий лимитер частоты запросов к API."""

    def __init__(
        self,
        token_source: TokenSource | None,
        session_factory: Callable[[], requests.Session] = requests.Session,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        """token_source=None — анонимный режим (публичные данные), используется в проверках."""
        self.token_source = token_source
        self.session_factory = session_factory
        self.sleep = sleep
        self.clock = clock
        self.request_count = 0
        self._thread_local = threading.local()
        self._limit_lock = threading.Lock()
        self._next_request_at = 0.0

    def get_json(self, path: str, params: Any = None) -> dict[str, Any]:
        """GET к API (`/api/<path>`), ответ в виде словаря."""
        url = f'{config.STEPIK_API_BASE}/api/{path.lstrip("/")}'
        response = self.request(RequestSpec('GET', url, params=params, is_api=True))
        try:
            data = response.json()
        except ValueError as error:
            raise ApiError(f'Некорректный JSON в ответе {path}', response.status_code) from error
        if not isinstance(data, dict):
            raise ApiError(f'Неожиданный формат ответа {path}', response.status_code)
        return data

    def send_view(self, assignment_id: int, step_id: int) -> None:
        """Отмечает просмотр шага: POST /api/views — единственный POST к API, разрешённый разделом 18 ТЗ."""
        body = {'view': {'assignment': assignment_id, 'step': step_id}}
        url = f'{config.STEPIK_API_BASE}/api/views'
        self.request(RequestSpec('POST', url, is_api=True, json_body=body))

    def paginate(self, resource: str, params: dict[str, Any] | None = None) -> Iterator[dict[str, Any]]:
        """Все объекты списка с пагинацией (meta.has_next); не больше 1000 страниц."""
        for page in range(1, MAX_PAGES + 1):
            query = dict(params or {})
            query['page'] = page
            data = self.get_json(resource, params=query)
            yield from data.get(resource, [])
            if not (data.get('meta') or {}).get('has_next'):
                return
        raise ApiError(f'Список {resource} длиннее {MAX_PAGES} страниц — остановлено, чтобы не зациклиться')

    def get_by_ids(self, resource: str, ids: Iterable[Any]) -> list[dict[str, Any]]:
        """Объекты по списку ID батчами по 100, в порядке ids; отсутствующие в ответе пропускаются."""
        unique_ids = list(dict.fromkeys(ids))
        found: dict[str, dict[str, Any]] = {}
        for batch in chunked(unique_ids, IDS_BATCH_SIZE):
            data = self.get_json(resource, params=[('ids[]', item) for item in batch])
            for obj in data.get(resource, []):
                found[str(obj.get('id'))] = obj
        return [found[str(item)] for item in unique_ids if str(item) in found]

    def get_one(self, resource: str, object_id: int) -> dict[str, Any]:
        """Один объект по ID; NotFoundError, если API его не вернул."""
        items = self.get_json(f'{resource}/{object_id}').get(resource) or []
        if not items:
            raise NotFoundError(f'{resource}/{object_id} не найден', 404)
        return dict(items[0])

    def get_current_user_id(self) -> int:
        """ID владельца токена (`/api/stepics/1` → profiles[0])."""
        profiles = self.get_json('stepics/1').get('profiles') or []
        is_guest = not profiles or profiles[0].get('is_guest') or not profiles[0].get('id')
        if is_guest:
            raise AuthError('API вернул гостевой профиль — токен недействителен. Выполните: python main.py auth')
        return int(profiles[0]['id'])

    def open_download(self, url: str, headers: dict[str, str] | None = None) -> requests.Response:
        """Потоковый GET файла (без лимита API; заголовок авторизации — только для хоста Stepik)."""
        return self.request(RequestSpec('GET', url, headers=headers or {}, is_stream=True))

    def probe_size(self, url: str) -> dict[str, Any]:
        """Размер, ETag и Last-Modified файла без загрузки тела.

        Сначала HEAD. CDN Stepik отвечает на HEAD кодом 405 (docs/DECISIONS.md), поэтому затем
        GET с Range: bytes=0-0 — полный размер приходит в Content-Range, тело (1 байт) не читается.
        """
        try:
            head = self.request(RequestSpec('HEAD', url))
            size_text = head.headers.get('Content-Length', '')
            if head.status_code == HTTPStatus.OK and size_text.isdigit():
                return _probe_result(int(size_text), head.headers)
        except ApiError as error:
            if error.status not in (403, 405, 501):
                raise
        response = self.request(RequestSpec('GET', url, headers={'Range': 'bytes=0-0'}, is_stream=True))
        response.close()
        total = response.headers.get('Content-Range', '').rsplit('/', 1)[-1]
        size = int(total) if response.status_code == HTTPStatus.PARTIAL_CONTENT and total.isdigit() else None
        return _probe_result(size, response.headers)

    def request(self, spec: RequestSpec) -> requests.Response:
        """HTTP-запрос с повторами по таблице раздела 4.5."""
        url = spec.url
        has_refreshed = False
        for attempt in range(config.HTTP_MAX_RETRIES + 1):
            response = self._send(spec, attempt)
            if response is None:
                continue
            is_unauthorized = response.status_code == HTTPStatus.UNAUTHORIZED
            can_retry_with_new_token = is_unauthorized and self._can_refresh(url) and not has_refreshed
            if can_retry_with_new_token:
                response.close()
                has_refreshed = True
                self._refresh_token()
                continue
            retry_after = response.headers.get('Retry-After')
            is_retry_status = response.status_code in RETRY_STATUSES and attempt < config.HTTP_MAX_RETRIES
            if is_retry_status and not _is_file_wait_too_long(spec, retry_after):
                self._wait_before_retry(attempt, retry_after, url)
                response.close()
                continue
            return _check_status(response, url)
        raise ApiError(f'Запрос не удался после {config.HTTP_MAX_RETRIES} повторов: {_short(url)}')

    def _send(self, spec: RequestSpec, attempt: int) -> requests.Response | None:
        all_headers = {'User-Agent': config.USER_AGENT, **spec.headers}
        if not spec.is_api:
            # у сжатого файла Content-Length — размер сжатых данных: его нельзя сравнить с файлом и докачать
            all_headers.setdefault('Accept-Encoding', 'identity')
        if self._can_refresh(spec.url) and self.token_source:
            all_headers['Authorization'] = f'Bearer {self.token_source(False)}'
        if spec.is_api:
            self._wait_for_rate_limit()
        with self._limit_lock:
            self.request_count += 1
        try:
            return self._session().request(
                spec.method,
                spec.url,
                params=spec.params,
                headers=all_headers,
                stream=spec.is_stream,
                json=spec.json_body,
                timeout=(config.HTTP_CONNECT_TIMEOUT, config.HTTP_READ_TIMEOUT),
            )
        except (requests.ConnectionError, requests.Timeout) as error:
            if attempt >= config.HTTP_MAX_RETRIES:
                raise ApiError(f'Сетевая ошибка ({error.__class__.__name__}): {_short(spec.url)}') from error
            self._wait_before_retry(attempt, None, spec.url)
            return None

    def _session(self) -> requests.Session:
        # requests.Session не потокобезопасен — у каждого потока своя сессия (раздел 4.5)
        session = getattr(self._thread_local, 'session', None)
        if session is None:
            session = self.session_factory()
            self._thread_local.session = session
        return session

    def _can_refresh(self, url: str) -> bool:
        # токен отправляется только на хост Stepik, не на CDN и не на сторонние сайты
        api_host = urlparse(config.STEPIK_API_BASE).hostname or ''
        host = urlparse(url).hostname or ''
        return self.token_source is not None and (host == api_host or host.endswith(f'.{api_host}'))

    def _refresh_token(self) -> None:
        if self.token_source is None:
            return
        logger.info('HTTP 401 — обновляю токен и повторяю запрос')
        self.token_source(True)

    def _wait_for_rate_limit(self) -> None:
        interval = 1.0 / config.API_RPS
        with self._limit_lock:
            now = self.clock()
            delay = self._next_request_at - now
            self._next_request_at = max(now, self._next_request_at) + interval
        if delay > 0:
            self.sleep(delay)

    def _wait_before_retry(self, attempt: int, retry_after: str | None, url: str) -> None:
        if retry_after and retry_after.strip().isdigit():
            delay = float(retry_after)
        else:
            delay = min(MAX_BACKOFF_SECONDS, 2**attempt) + random.uniform(0, 1)
        logger.warning('Повтор запроса %s через %.1f с (попытка %d)', _short(url), delay, attempt + 1)
        self.sleep(delay)


def _is_file_wait_too_long(spec: RequestSpec, retry_after: str | None) -> bool:
    # сторонний сервер может попросить ждать часами: один файл не должен останавливать остальные
    seconds_text = (retry_after or '').strip()
    return not spec.is_api and seconds_text.isdigit() and int(seconds_text) > MAX_BACKOFF_SECONDS


def _check_status(response: requests.Response, url: str) -> requests.Response:
    status = response.status_code
    # 416 не ошибка: запрошенная часть начинается за концом файла
    if status < HTTPStatus.BAD_REQUEST or status == HTTPStatus.REQUESTED_RANGE_NOT_SATISFIABLE:
        return response
    response.close()
    if status == HTTPStatus.UNAUTHORIZED:
        raise AuthError('Нет авторизации (401) после обновления токена. Выполните: python main.py auth')
    if status == HTTPStatus.FORBIDDEN:
        raise ForbiddenError(f'Нет доступа (403): {_short(url)}', status)
    if status == HTTPStatus.NOT_FOUND:
        raise NotFoundError(f'Не найдено (404): {_short(url)}', status)
    raise ApiError(f'HTTP {status}: {_short(url)}', status)


def _probe_result(size: int | None, headers: Any) -> dict[str, Any]:
    return {'size': size, 'etag': headers.get('ETag'), 'last_modified': headers.get('Last-Modified')}


def _short(url: str) -> str:
    # в логи и сообщения идёт только путь: в query могут быть параметры подписи
    parsed = urlparse(url)
    return f'{parsed.hostname}{parsed.path}'
