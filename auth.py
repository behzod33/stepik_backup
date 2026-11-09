"""OAuth2 Authorization Code flow for Stepik with secure token storage and refresh."""

from __future__ import annotations

import logging
import os
import secrets
import threading
import time
import webbrowser
from dataclasses import asdict, dataclass
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlencode, urlparse

import requests

from config import Settings
from utils import atomic_write_json, read_json

logger = logging.getLogger(__name__)

# Refresh a bit earlier than the real expiry to avoid races.
EXPIRY_MARGIN_SECONDS = 120

GRANT_AUTH_CODE = "authorization_code"
GRANT_CLIENT_CREDENTIALS = "client_credentials"
GRANT_CHOICES = ("auto", "authorization-code", "client-credentials")


class AuthError(RuntimeError):
    """Raised on any authorization failure."""


@dataclass
class Token:
    """OAuth2 token bundle as returned by Stepik plus the time it was obtained."""

    access_token: str
    token_type: str = "Bearer"
    expires_in: int = 36000
    refresh_token: str | None = None
    scope: str | None = None
    obtained_at: float = 0.0
    grant: str = GRANT_AUTH_CODE

    @classmethod
    def from_response(cls, payload: dict[str, Any], now: float | None = None, grant: str = GRANT_AUTH_CODE) -> Token:
        """Build a token from the OAuth token endpoint JSON."""
        if "access_token" not in payload:
            raise AuthError("Ответ сервера авторизации не содержит access_token")
        return cls(
            access_token=payload["access_token"],
            token_type=payload.get("token_type", "Bearer"),
            expires_in=int(payload.get("expires_in") or 36000),
            refresh_token=payload.get("refresh_token"),
            scope=payload.get("scope"),
            obtained_at=now if now is not None else time.time(),
            grant=grant,
        )

    @property
    def expires_at(self) -> float:
        """Unix time when the access token expires."""
        return self.obtained_at + self.expires_in

    def is_expired(self, now: float | None = None) -> bool:
        """True if the token is expired or about to expire."""
        return (now if now is not None else time.time()) >= self.expires_at - EXPIRY_MARGIN_SECONDS


class TokenStore:
    """Persists tokens in a JSON file with owner-only permissions (0600)."""

    def __init__(self, path: Path) -> None:
        self.path = path

    def load(self) -> Token | None:
        """Return the stored token or ``None``."""
        data = read_json(self.path)
        if not isinstance(data, dict) or "access_token" not in data:
            return None
        known = Token.__dataclass_fields__.keys()
        return Token(**{k: v for k, v in data.items() if k in known})

    def save(self, token: Token) -> None:
        """Atomically store the token, restricting file permissions."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(self.path.parent, 0o700)
        except OSError:  # pragma: no cover - e.g. unsupported FS
            pass
        atomic_write_json(self.path, asdict(token), mode=0o600)

    def clear(self) -> None:
        """Delete stored token."""
        self.path.unlink(missing_ok=True)


class _CallbackHandler(BaseHTTPRequestHandler):
    """Receives the redirect from Stepik with ``code`` and ``state``."""

    server: _CallbackServer

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        if parsed.path != self.server.expected_path:
            self.send_response(404)
            self.end_headers()
            return
        params = {k: v[0] for k, v in parse_qs(parsed.query).items()}
        self.server.result = params
        ok = "code" in params and params.get("state") == self.server.expected_state
        body = (
            "Авторизация Stepik завершена. Это окно можно закрыть."
            if ok
            else "Ошибка авторизации Stepik. Вернитесь в терминал."
        )
        self.send_response(200 if ok else 400)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.end_headers()
        self.wfile.write(f"<html><body><h3>{body}</h3></body></html>".encode())
        self.server.done.set()

    def log_message(self, format: str, *args: Any) -> None:
        """Silence default stderr logging (URL contains the auth code)."""


class _CallbackServer(HTTPServer):
    def __init__(self, address: tuple[str, int], expected_path: str, expected_state: str) -> None:
        super().__init__(address, _CallbackHandler)
        self.expected_path = expected_path
        self.expected_state = expected_state
        self.result: dict[str, str] | None = None
        self.done = threading.Event()


class StepikAuth:
    """Implements Authorization Code flow, token refresh and token access."""

    def __init__(self, settings: Settings, store: TokenStore | None = None, session: requests.Session | None = None) -> None:
        self.settings = settings
        self.store = store or TokenStore(settings.token_file)
        self.session = session or requests.Session()
        self._lock = threading.Lock()
        self._token: Token | None = None

    # --- Authorization Code flow -------------------------------------------------
    def build_authorize_url(self, state: str) -> str:
        """Return the URL the user must open to grant access."""
        query = urlencode(
            {
                "response_type": "code",
                "client_id": self.settings.client_id,
                "redirect_uri": self.settings.redirect_uri,
                "state": state,
            }
        )
        return f"{self.settings.authorize_url}?{query}"

    def supports_authorization_code(self) -> bool:
        """Probe whether the app is allowed to use the authorization-code grant.

        Sends a deliberately invalid code: an app registered for this grant gets
        ``invalid_grant``, a differently configured app gets ``unauthorized_client``.
        """
        self.settings.require_oauth()
        try:
            response = self.session.post(
                self.settings.token_url,
                data={"grant_type": GRANT_AUTH_CODE, "code": "probe", "redirect_uri": self.settings.redirect_uri},
                auth=(self.settings.client_id, self.settings.client_secret),
                timeout=self.settings.request_timeout,
            )
            error = response.json().get("error", "")
        except (requests.RequestException, ValueError):
            return True  # cannot tell — try the normal flow
        if error == "invalid_client":
            raise AuthError("Неверный STEPIK_CLIENT_ID или STEPIK_CLIENT_SECRET")
        return error != "unauthorized_client"

    def login(self, open_browser: bool = True, grant: str = "auto") -> Token:
        """Obtain a token.

        ``grant``: ``authorization-code`` (browser flow), ``client-credentials``
        (token of the app owner, no browser) or ``auto`` (detect by app config).
        """
        self.settings.require_oauth()
        if grant == "client-credentials" or (grant == "auto" and not self.supports_authorization_code()):
            if grant == "auto":
                print(
                    "Приложение Stepik не разрешает grant authorization-code — "
                    "использую client-credentials (токен владельца приложения).",
                    flush=True,
                )
            token = self.login_client_credentials()
            logger.info("Авторизация client-credentials выполнена")
            return token
        return self.login_authorization_code(open_browser)

    def login_client_credentials(self) -> Token:
        """Client Credentials grant: acts as the user who owns the OAuth app."""
        return self._token_request({"grant_type": GRANT_CLIENT_CREDENTIALS}, grant=GRANT_CLIENT_CREDENTIALS)

    def login_authorization_code(self, open_browser: bool = True) -> Token:
        """Run the full interactive flow: browser → local callback → token exchange."""
        self.settings.require_oauth()
        redirect = urlparse(self.settings.redirect_uri)
        host = redirect.hostname or "127.0.0.1"
        port = redirect.port or 80
        state = secrets.token_urlsafe(24)
        server = _CallbackServer((host, port), redirect.path or "/", state)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            url = self.build_authorize_url(state)
            print("Откройте в браузере ссылку для авторизации Stepik:\n")
            print(url + "\n", flush=True)
            if open_browser:
                webbrowser.open(url)
            print(f"Ожидание ответа на {self.settings.redirect_uri} ...", flush=True)
            if not server.done.wait(timeout=self.settings.auth_timeout):
                raise AuthError("Истекло время ожидания авторизации в браузере")
        finally:
            server.shutdown()
            server.server_close()

        params = server.result or {}
        if params.get("state") != state:
            raise AuthError("Неверный параметр state — возможная CSRF-атака, авторизация прервана")
        if "error" in params:
            raise AuthError(f"Stepik вернул ошибку авторизации: {params['error']}")
        code = params.get("code")
        if not code:
            raise AuthError("В ответе отсутствует authorization code")
        token = self.exchange_code(code)
        logger.info("Авторизация выполнена успешно")
        return token

    def exchange_code(self, code: str) -> Token:
        """Exchange authorization code for access/refresh tokens."""
        return self._token_request(
            {"grant_type": "authorization_code", "code": code, "redirect_uri": self.settings.redirect_uri}
        )

    def refresh(self) -> Token:
        """Refresh the access token using the stored refresh token."""
        current = self._token or self.store.load()
        if current and current.grant == GRANT_CLIENT_CREDENTIALS:
            logger.info("Повторное получение токена client-credentials")
            return self.login_client_credentials()
        if not current or not current.refresh_token:
            raise AuthError("Нет refresh token. Выполните: python main.py auth")
        logger.info("Обновление access token")
        return self._token_request({"grant_type": "refresh_token", "refresh_token": current.refresh_token})

    def _token_request(self, data: dict[str, str], grant: str = GRANT_AUTH_CODE) -> Token:
        self.settings.require_oauth()
        try:
            response = self.session.post(
                self.settings.token_url,
                data=data,
                auth=(self.settings.client_id, self.settings.client_secret),
                timeout=self.settings.request_timeout,
            )
        except requests.RequestException as exc:
            raise AuthError(f"Сетевая ошибка при запросе токена: {exc.__class__.__name__}") from exc
        if response.status_code != 200:
            try:
                err = response.json().get("error", "")
            except ValueError:
                err = ""
            raise AuthError(f"Сервер авторизации ответил HTTP {response.status_code} {err}".strip())
        token = Token.from_response(response.json(), grant=grant)
        if not token.refresh_token and self._token and self._token.refresh_token:
            token.refresh_token = self._token.refresh_token
        self.store.save(token)
        self._token = token
        return token

    # --- Token access -----------------------------------------------------------
    def get_access_token(self, force_refresh: bool = False) -> str:
        """Return a valid access token, refreshing it if necessary."""
        with self._lock:
            if self._token is None:
                self._token = self.store.load()
            if self._token is None:
                raise AuthError("Вы не авторизованы. Выполните: python main.py auth")
            if force_refresh or self._token.is_expired():
                self.refresh()
            assert self._token is not None
            return self._token.access_token

    def has_token(self) -> bool:
        """True if a token file exists."""
        return self.store.load() is not None
