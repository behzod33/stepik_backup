"""Thin, robust client for the official Stepik REST API (https://stepik.org/api/docs)."""

from __future__ import annotations

import logging
import random
import threading
import time
from collections.abc import Callable, Iterable, Iterator
from typing import Any
from urllib.parse import urlparse

import requests

from config import Settings
from utils import chunked

logger = logging.getLogger(__name__)

# Verified against the live API: ``ids[]`` batches of up to 200 work; 100 keeps URLs short.
IDS_BATCH_SIZE = 100
RETRY_STATUSES = {429, 500, 502, 503, 504}
USER_AGENT = "stepik-backup-manager/2.0"


class ApiError(RuntimeError):
    """Generic API failure."""

    def __init__(self, message: str, status: int | None = None, url: str | None = None) -> None:
        super().__init__(message)
        self.status = status
        self.url = url


class NotAuthorizedError(ApiError):
    """HTTP 401 that could not be fixed by refreshing the token."""


class ForbiddenError(ApiError):
    """HTTP 403 — no access (e.g. paid or closed content)."""


class NotFoundError(ApiError):
    """HTTP 404."""


class RateLimiter:
    """Thread-safe minimum interval between calls (``rate`` calls per second; 0 disables)."""

    def __init__(self, rate: float, clock: Callable[[], float] = time.monotonic, sleep: Callable[[float], None] = time.sleep) -> None:
        self.interval = 1.0 / rate if rate and rate > 0 else 0.0
        self._clock = clock
        self._sleep = sleep
        self._lock = threading.Lock()
        self._next = 0.0

    def wait(self) -> None:
        """Block until the next call is allowed."""
        if not self.interval:
            return
        with self._lock:
            now = self._clock()
            delay = self._next - now
            self._next = max(now, self._next) + self.interval
        if delay > 0:
            self._sleep(delay)


class StepikClient:
    """Read-only Stepik API client with auth, retries, backoff, rate limit and pagination."""

    def __init__(
        self,
        settings: Settings,
        token_provider: Callable[[bool], str] | None = None,
        session: requests.Session | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        """
        Args:
            settings: application settings.
            token_provider: callable ``(force_refresh) -> access_token``; ``None`` for anonymous access.
            session: optional pre-configured session (used in tests for API calls and downloads).
            sleep: sleep function (injectable for tests).
        """
        self.settings = settings
        self.token_provider = token_provider
        self._injected_session = session
        self.session = session or requests.Session()
        self.session.headers.setdefault("User-Agent", USER_AGENT)
        self._sleep = sleep
        self._api_host = urlparse(settings.base_url).hostname or "stepik.org"
        self._limiter = RateLimiter(settings.requests_per_second, sleep=sleep)
        self._local = threading.local()
        self._count_lock = threading.Lock()
        self.request_count = 0

    # --- Low-level ----------------------------------------------------------------
    def _auth_headers(self, force_refresh: bool = False) -> dict[str, str]:
        if not self.token_provider:
            return {}
        return {"Authorization": f"Bearer {self.token_provider(force_refresh)}"}

    def is_stepik_url(self, url: str) -> bool:
        """True if URL points at the Stepik host (auth header may be sent there)."""
        host = urlparse(url).hostname or ""
        return host == self._api_host or host.endswith("." + self._api_host)

    def _session_for(self, url: str) -> requests.Session:
        """API calls share one session; downloads get a per-thread session (thread safety)."""
        if self._injected_session is not None or url.startswith(self.settings.api_url):
            return self.session
        sess = getattr(self._local, "session", None)
        if sess is None:
            sess = requests.Session()
            sess.headers["User-Agent"] = USER_AGENT
            self._local.session = sess
        return sess

    def request(
        self,
        method: str,
        url: str,
        *,
        params: Any = None,
        stream: bool = False,
        headers: dict[str, str] | None = None,
    ) -> requests.Response:
        """Perform an HTTP request with retries; raise typed errors on failure."""
        if not url.startswith("http"):
            url = f"{self.settings.api_url}/{url.lstrip('/')}"
        send_auth = self.is_stepik_url(url)
        is_api = url.startswith(self.settings.api_url)
        session = self._session_for(url)
        refreshed = False
        attempt = 0
        while True:
            attempt += 1
            all_headers = dict(headers or {})
            if send_auth:
                all_headers.update(self._auth_headers(force_refresh=False))
            if is_api:
                self._limiter.wait()
            try:
                with self._count_lock:
                    self.request_count += 1
                response = session.request(
                    method, url, params=params, headers=all_headers, timeout=self.settings.request_timeout, stream=stream
                )
            except (requests.ConnectionError, requests.Timeout) as exc:
                if attempt > self.settings.max_retries:
                    raise ApiError(f"Сетевая ошибка после {attempt} попыток: {exc.__class__.__name__}", url=url) from exc
                self._backoff(attempt, None, url, exc.__class__.__name__)
                continue

            status = response.status_code
            if status < 400 or status == 416:
                return response
            if status == 401 and send_auth and self.token_provider and not refreshed:
                logger.info("HTTP 401, пробую обновить токен")
                refreshed = True
                response.close()
                self.token_provider(True)
                continue
            if status in RETRY_STATUSES and attempt <= self.settings.max_retries:
                retry_after = response.headers.get("Retry-After")
                response.close()
                self._backoff(attempt, retry_after, url, f"HTTP {status}")
                continue
            response.close()
            if status == 401:
                raise NotAuthorizedError("Нет авторизации (401). Выполните: python main.py auth", status, url)
            if status == 403:
                raise ForbiddenError("Доступ запрещён (403)", status, url)
            if status == 404:
                raise NotFoundError("Не найдено (404)", status, url)
            raise ApiError(f"HTTP {status}", status, url)

    def _backoff(self, attempt: int, retry_after: str | None, url: str, reason: str) -> None:
        if retry_after and retry_after.strip().isdigit():
            delay = float(retry_after)
        else:
            delay = min(60.0, 2 ** (attempt - 1)) + random.uniform(0, 0.5)
        logger.warning("%s для %s — повтор через %.1f с (попытка %d)", reason, urlparse(url).path, delay, attempt)
        self._sleep(delay)

    def get_json(self, path: str, params: Any = None) -> dict[str, Any]:
        """GET a JSON document."""
        response = self.request("GET", path, params=params)
        try:
            return response.json()
        except ValueError as exc:
            raise ApiError("Некорректный JSON в ответе", response.status_code, getattr(response, "url", None)) from exc

    # --- High-level ---------------------------------------------------------------
    def paginate(self, resource: str, params: dict[str, Any] | None = None, key: str | None = None) -> Iterator[dict[str, Any]]:
        """Iterate over all objects of a paginated list endpoint (``meta.has_next``)."""
        key = key or resource
        page = 1
        while True:
            query = dict(params or {})
            query["page"] = page
            data = self.get_json(resource, params=query)
            yield from data.get(key, [])
            meta = data.get("meta") or {}
            if not meta.get("has_next"):
                break
            page += 1

    def get_by_ids(self, resource: str, ids: Iterable[Any], key: str | None = None) -> list[dict[str, Any]]:
        """Fetch objects by ids in batches, preserving the order of ``ids`` (ids may be int or str)."""
        key = key or resource
        unique = list(dict.fromkeys(ids))
        found: dict[str, dict[str, Any]] = {}
        for batch in chunked(unique, IDS_BATCH_SIZE):
            data = self.get_json(resource, params=[("ids[]", i) for i in batch])
            for obj in data.get(key, []):
                found[str(obj["id"])] = obj
        return [found[str(i)] for i in unique if str(i) in found]

    def get_one(self, resource: str, obj_id: int, key: str | None = None) -> dict[str, Any]:
        """Fetch a single object by id."""
        key = key or resource
        data = self.get_json(f"{resource}/{int(obj_id)}")
        items = data.get(key) or []
        if not items:
            raise NotFoundError(f"{resource}/{obj_id} не найден", 404)
        return items[0]

    def current_user(self) -> dict[str, Any]:
        """Return the authenticated user's profile (``/api/stepics/1``)."""
        data = self.get_json("stepics/1")
        profiles = data.get("profiles") or []
        if not profiles or not profiles[0].get("id") or profiles[0].get("is_guest"):
            raise NotAuthorizedError("API вернул гостевой профиль — токен недействителен", 401)
        return profiles[0]

    def download(self, url: str, headers: dict[str, str] | None = None) -> requests.Response:
        """Start a streamed GET download (auth header only for Stepik hosts)."""
        return self.request("GET", url, stream=True, headers=headers)

    def head(self, url: str) -> requests.Response:
        """HEAD request (size / ETag / Last-Modified) without downloading the body."""
        response = self.request("HEAD", url)
        response.close()
        return response

    def probe(self, url: str) -> dict[str, Any]:
        """Remote file metadata without downloading it: ``{size, etag, last_modified}``.

        Tries HEAD first; Stepik's CDN answers HEAD with 405, so falls back to a 1-byte
        ranged GET (``Range: bytes=0-0``) and reads the total size from ``Content-Range``.
        """
        headers: Any = {}
        size: int | None = None
        try:
            head = self.head(url)
            if head.status_code < 300:
                headers = head.headers
                length = headers.get("Content-Length")
                size = int(length) if length and length.isdigit() else None
        except ApiError as exc:
            if exc.status not in (405, 501, 403):
                raise
        if size is None:
            response = self.request("GET", url, stream=True, headers={"Range": "bytes=0-0"})
            try:
                headers = response.headers
                content_range = headers.get("Content-Range", "")
                total = content_range.rsplit("/", 1)[-1]
                if response.status_code == 206 and total.isdigit():
                    size = int(total)
                elif response.status_code == 200 and (headers.get("Content-Length") or "").isdigit():
                    size = int(headers["Content-Length"])  # server ignored Range; body is not read
            finally:
                response.close()
        return {"size": size, "etag": headers.get("ETag"), "last_modified": headers.get("Last-Modified")}
