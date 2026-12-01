"""Авторизация OAuth2 в Stepik: автоопределение grant, получение, хранение и обновление токена (раздел 3 ТЗ)."""

import logging
import secrets
import threading
import time
import webbrowser
from collections.abc import Callable
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlencode, urlparse

import requests

import config
from utils import is_interactive, read_json, say, write_json_atomic

logger = logging.getLogger(__name__)

GRANT_AUTHORIZATION_CODE = 'authorization_code'
GRANT_CLIENT_CREDENTIALS = 'client_credentials'
CLI_GRANTS = {'authorization-code': GRANT_AUTHORIZATION_CODE, 'client-credentials': GRANT_CLIENT_CREDENTIALS}
PROBE_CODE = 'invalid-probe-code'
EXPIRY_MARGIN_SECONDS = 60
CALLBACK_TIMEOUT_SECONDS = 300
DEFAULT_EXPIRES_IN = 36000
DEFAULT_CALLBACK_HOST = '127.0.0.1'
DEFAULT_CALLBACK_PORT = 80
TOKEN_FILE_MODE = 0o600

TokenSource = Callable[[bool], str]


class AuthError(RuntimeError):
    """Ошибка авторизации; CLI завершается с кодом 3."""


def authorize_url() -> str:
    """Адрес страницы авторизации Stepik."""
    return f'{config.STEPIK_API_BASE}/oauth2/authorize/'


def token_url() -> str:
    """Адрес token endpoint."""
    return f'{config.STEPIK_API_BASE}/oauth2/token/'


def detect_grant(session: requests.Session) -> str:
    """Определяет grant, разрешённый приложению, пробным запросом с заведомо неверным кодом (раздел 3.2)."""
    response = _post_token(session, {'grant_type': GRANT_AUTHORIZATION_CODE, 'code': PROBE_CODE})
    error = _read_error(response)
    if error == 'invalid_grant':
        return GRANT_AUTHORIZATION_CODE
    if error == 'unauthorized_client':
        return GRANT_CLIENT_CREDENTIALS
    raise AuthError(f'Неожиданный ответ token endpoint: HTTP {response.status_code}, error={error or "—"}')


def login(token_file: Path, grant_choice: str | None, session: requests.Session | None = None) -> dict[str, Any]:
    """Получает токен (с автоопределением grant или выбранным явно) и сохраняет его в token_file."""
    _require_credentials()
    session = session or requests.Session()
    grant = CLI_GRANTS[grant_choice] if grant_choice else detect_grant(session)
    if grant == GRANT_CLIENT_CREDENTIALS:
        token = request_token(session, {'grant_type': GRANT_CLIENT_CREDENTIALS})
    else:
        code = run_authorization_code_flow()
        token = request_token(session, {'grant_type': GRANT_AUTHORIZATION_CODE, 'code': code})
    save_token(token_file, token)
    return token


def request_token(session: requests.Session, data: dict[str, str]) -> dict[str, Any]:
    """Запрашивает токен и приводит ответ к формату файла токенов (раздел 3.5)."""
    response = _post_token(session, data)
    if response.status_code != HTTPStatus.OK:
        error = _read_error(response)
        raise AuthError(f'Сервер авторизации ответил HTTP {response.status_code}, error={error or "—"}')
    payload = response.json()
    if 'access_token' not in payload:
        raise AuthError('В ответе сервера авторизации нет access_token')
    expires_in = int(payload.get('expires_in') or DEFAULT_EXPIRES_IN)
    return {
        'access_token': payload['access_token'],
        'refresh_token': payload.get('refresh_token'),
        'token_type': payload.get('token_type', 'Bearer'),
        'expires_at': int(time.time()) + expires_in,
        'grant_type': data['grant_type'] if data['grant_type'] != 'refresh_token' else GRANT_AUTHORIZATION_CODE,
        'scope': payload.get('scope'),
    }


def run_authorization_code_flow() -> str:
    """Authorization Code Flow: браузер → локальный callback → код авторизации (раздел 3.3)."""
    if not is_interactive():
        raise AuthError('Нужен вход в браузере, а программа запущена без терминала. Выполните: python main.py auth')
    redirect = urlparse(config.STEPIK_REDIRECT_URI)
    state = secrets.token_urlsafe(32)
    address = (redirect.hostname or DEFAULT_CALLBACK_HOST, redirect.port or DEFAULT_CALLBACK_PORT)
    server = _CallbackServer(address, redirect.path or '/')
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        url = build_authorize_url(state)
        say('Откройте в браузере ссылку и подтвердите доступ (если браузер не открылся сам):')
        say(url)
        webbrowser.open(url)
        if not server.is_done.wait(timeout=CALLBACK_TIMEOUT_SECONDS):
            raise AuthError('Истекло время ожидания авторизации в браузере (300 с)')
    finally:
        server.shutdown()
        server.server_close()
    return _extract_code(server.callback_params, state)


def build_authorize_url(state: str) -> str:
    """Ссылка на страницу авторизации с параметрами приложения."""
    query = urlencode(
        {
            'response_type': 'code',
            'client_id': config.STEPIK_CLIENT_ID,
            'redirect_uri': config.STEPIK_REDIRECT_URI,
            'state': state,
        },
    )
    return f'{authorize_url()}?{query}'


def load_token(token_file: Path) -> dict[str, Any] | None:
    """Читает файл токенов; при отсутствии — переносит токен из файла старого формата (до ТЗ)."""
    token = read_json(token_file, default=None)
    if isinstance(token, dict) and token.get('access_token'):
        return token
    legacy = read_json(config.LEGACY_TOKEN_FILE, default=None)
    if not isinstance(legacy, dict) or not legacy.get('access_token'):
        return None
    migrated = _convert_legacy_token(legacy)
    save_token(token_file, migrated)
    logger.info('Токен перенесён из файла старого формата в %s', token_file.name)
    return migrated


def save_token(token_file: Path, token: dict[str, Any]) -> None:
    """Сохраняет токен атомарно и ограничивает права на файл (POSIX)."""
    write_json_atomic(token_file, token)
    try:
        token_file.chmod(TOKEN_FILE_MODE)
    except OSError as error:
        logger.warning('Не удалось установить права 600 на файл токенов: %s', error)


def is_token_expired(token: dict[str, Any], now: float | None = None) -> bool:
    """Токен считается истёкшим за 60 секунд до expires_at."""
    current_time = time.time() if now is None else now
    return current_time >= float(token.get('expires_at') or 0) - EXPIRY_MARGIN_SECONDS


def refresh(token: dict[str, Any], session: requests.Session) -> dict[str, Any]:
    """Обновляет токен по правилам его grant (раздел 3.5)."""
    if token.get('grant_type') == GRANT_CLIENT_CREDENTIALS:
        return request_token(session, {'grant_type': GRANT_CLIENT_CREDENTIALS})
    refresh_token = token.get('refresh_token')
    if not refresh_token:
        raise AuthError('Токен истёк, а refresh token нет. Выполните: python main.py auth')
    try:
        new_token = request_token(session, {'grant_type': 'refresh_token', 'refresh_token': refresh_token})
    except AuthError as error:
        raise AuthError(f'Не удалось обновить токен ({error}). Выполните: python main.py auth') from error
    new_token['refresh_token'] = new_token.get('refresh_token') or refresh_token
    return new_token


def make_token_source(token_file: Path, session: requests.Session | None = None) -> TokenSource:
    """Возвращает функцию «дай действующий access token», которая сама обновляет истёкший токен.

    Аргумент функции force_refresh=True обновляет токен принудительно (после ответа 401).
    """
    session = session or requests.Session()
    lock = threading.Lock()
    state: dict[str, Any] = {'token': None}

    def get_access_token(force_refresh: bool) -> str:
        with lock:
            token = state['token'] or load_token(token_file)
            if token is None:
                raise AuthError('Вы не авторизованы. Выполните: python main.py auth')
            if force_refresh or is_token_expired(token):
                token = refresh(token, session)
                save_token(token_file, token)
            state['token'] = token
            return str(token['access_token'])

    return get_access_token


def _require_credentials() -> None:
    missing = [name for name in ('STEPIK_CLIENT_ID', 'STEPIK_CLIENT_SECRET') if not getattr(config, name)]
    if missing:
        raise AuthError(f'В .env не заданы: {", ".join(missing)} (см. .env.example)')


def _post_token(session: requests.Session, data: dict[str, str]) -> requests.Response:
    _require_credentials()
    payload = dict(data)
    if payload['grant_type'] == GRANT_AUTHORIZATION_CODE:
        payload['redirect_uri'] = config.STEPIK_REDIRECT_URI
    try:
        return session.post(
            token_url(),
            data=payload,
            auth=(config.STEPIK_CLIENT_ID, config.STEPIK_CLIENT_SECRET),
            timeout=(config.HTTP_CONNECT_TIMEOUT, config.HTTP_READ_TIMEOUT),
        )
    except requests.RequestException as error:
        raise AuthError(f'Нет связи с сервером авторизации: {error.__class__.__name__}') from error


def _read_error(response: requests.Response) -> str:
    try:
        return str(response.json().get('error') or '')
    except ValueError:
        return ''


def _convert_legacy_token(legacy: dict[str, Any]) -> dict[str, Any]:
    obtained_at = float(legacy.get('obtained_at') or 0)
    grant = legacy.get('grant') or GRANT_AUTHORIZATION_CODE
    return {
        'access_token': legacy['access_token'],
        'refresh_token': legacy.get('refresh_token'),
        'token_type': legacy.get('token_type', 'Bearer'),
        'expires_at': int(obtained_at + int(legacy.get('expires_in') or DEFAULT_EXPIRES_IN)),
        'grant_type': grant,
        'scope': legacy.get('scope'),
    }


def _extract_code(params: dict[str, str], state: str) -> str:
    if params.get('state') != state:
        raise AuthError('Неверный параметр state в ответе авторизации — запрос отклонён (защита от подмены)')
    if params.get('error'):
        raise AuthError(f'Stepik отклонил авторизацию: {params["error"]}')
    code = params.get('code')
    if not code:
        raise AuthError('В ответе авторизации нет кода')
    return code


class _CallbackHandler(BaseHTTPRequestHandler):
    """Обработчик callback-запроса браузера (класс требуется модулем http.server)."""

    server: '_CallbackServer'

    def do_GET(self) -> None:
        """Принимает code и state, отвечает страницей «можно закрыть окно»."""
        parsed = urlparse(self.path)
        if parsed.path != self.server.callback_path:
            self.send_response(HTTPStatus.NOT_FOUND)
            self.end_headers()
            return
        self.server.callback_params = {key: values[0] for key, values in parse_qs(parsed.query).items()}
        self.send_response(HTTPStatus.OK)
        self.send_header('Content-Type', 'text/html; charset=utf-8')
        self.end_headers()
        self.wfile.write('<h3>Авторизация завершена, окно можно закрыть.</h3>'.encode())
        self.server.is_done.set()

    def log_message(self, format: str, *args: Any) -> None:
        """Не печатает запросы: в URL есть код авторизации."""


class _CallbackServer(HTTPServer):
    """Локальный HTTP-сервер для callback (класс требуется модулем http.server)."""

    def __init__(self, address: tuple[str, int], callback_path: str) -> None:
        """Запоминает ожидаемый путь callback."""
        super().__init__(address, _CallbackHandler)
        self.callback_path = callback_path
        self.callback_params: dict[str, str] = {}
        self.is_done = threading.Event()
