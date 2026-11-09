"""Тесты авторизации: автоопределение grant, state, обновление токена, истечение, права файла (раздел 15.10)."""

import os
import sys
import time
from pathlib import Path
from typing import Any

import pytest

import auth
import config
from tests.conftest import FakeResponse


class TokenEndpoint:
    """Замена сессии для token endpoint: отдаёт заранее заданные ответы и запоминает запросы."""

    def __init__(self, responses: list[FakeResponse]) -> None:
        """responses — ответы по порядку."""
        self.responses = list(responses)
        self.requests: list[dict[str, Any]] = []

    def post(self, url: str, **kwargs: Any) -> FakeResponse:
        """POST на token endpoint."""
        self.requests.append(kwargs.get('data') or {})
        return self.responses.pop(0)


@pytest.fixture(autouse=True)
def oauth_credentials(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Синтетические client id/secret и отсутствие старого файла токенов."""
    monkeypatch.setattr(config, 'STEPIK_CLIENT_ID', 'test-client')
    monkeypatch.setattr(config, 'STEPIK_CLIENT_SECRET', 'test-secret-value')
    monkeypatch.setattr(config, 'LEGACY_TOKEN_FILE', tmp_path / 'no-legacy.json')


def test_detect_grant_invalid_grant_means_authorization_code() -> None:
    """invalid_grant на пробный код — Authorization Code Flow."""
    endpoint = TokenEndpoint([FakeResponse(400, {'error': 'invalid_grant'})])

    grant = auth.detect_grant(endpoint)  # type: ignore[arg-type]  # синтетическая сессия

    assert grant == auth.GRANT_AUTHORIZATION_CODE
    assert endpoint.requests[0]['code'] == auth.PROBE_CODE


def test_detect_grant_unauthorized_client_means_client_credentials() -> None:
    """unauthorized_client — Client Credentials."""
    endpoint = TokenEndpoint([FakeResponse(401, {'error': 'unauthorized_client'})])

    assert auth.detect_grant(endpoint) == auth.GRANT_CLIENT_CREDENTIALS  # type: ignore[arg-type]  # синтетическая сессия


def test_detect_grant_other_answer_is_error() -> None:
    """Любой другой ответ — ошибка авторизации."""
    endpoint = TokenEndpoint([FakeResponse(500, {'error': 'server_error'})])

    with pytest.raises(auth.AuthError):
        auth.detect_grant(endpoint)  # type: ignore[arg-type]  # синтетическая сессия


def test_callback_with_wrong_state_is_rejected() -> None:
    """Несовпадение state — токен не запрашивается."""
    with pytest.raises(auth.AuthError):
        auth._extract_code({'code': 'abc', 'state': 'other'}, 'expected')


def test_login_client_credentials_saves_token_with_expires_at(tmp_path: Path) -> None:
    """Client Credentials: токен сохраняется с expires_at и grant_type."""
    endpoint = TokenEndpoint([FakeResponse(200, {'access_token': 'AT', 'expires_in': 100})])
    token_file = tmp_path / 'token.json'

    token = auth.login(token_file, 'client-credentials', endpoint)  # type: ignore[arg-type]  # синтетическая сессия

    assert auth.load_token(token_file) == token
    assert token['grant_type'] == auth.GRANT_CLIENT_CREDENTIALS
    assert abs(token['expires_at'] - (time.time() + 100)) < 5


def test_token_is_expired_60_seconds_before_expires_at() -> None:
    """Токен считается истёкшим за 60 секунд до expires_at."""
    token = {'expires_at': 1000}

    assert not auth.is_token_expired(token, now=939)
    assert auth.is_token_expired(token, now=941)


def test_refresh_authorization_code_uses_refresh_token() -> None:
    """authorization_code обновляется через refresh_token; refresh_token сохраняется, если сервер его не вернул."""
    endpoint = TokenEndpoint([FakeResponse(200, {'access_token': 'NEW', 'expires_in': 100})])
    token = {'access_token': 'OLD', 'refresh_token': 'RT', 'grant_type': auth.GRANT_AUTHORIZATION_CODE}

    new_token = auth.refresh(token, endpoint)  # type: ignore[arg-type]  # синтетическая сессия

    assert endpoint.requests[0] == {'grant_type': 'refresh_token', 'refresh_token': 'RT'}
    assert new_token['access_token'] == 'NEW' and new_token['refresh_token'] == 'RT'


def test_refresh_client_credentials_requests_new_token() -> None:
    """client_credentials обновляется новым запросом без участия владельца."""
    endpoint = TokenEndpoint([FakeResponse(200, {'access_token': 'CC2', 'expires_in': 100})])
    token = {'access_token': 'OLD', 'grant_type': auth.GRANT_CLIENT_CREDENTIALS}

    assert auth.refresh(token, endpoint)['access_token'] == 'CC2'  # type: ignore[arg-type]  # синтетическая сессия
    assert endpoint.requests[0] == {'grant_type': 'client_credentials'}


def test_token_source_refreshes_expired_token(tmp_path: Path) -> None:
    """Источник токена сам обновляет истёкший токен и сохраняет его в файл."""
    token_file = tmp_path / 'token.json'
    auth.save_token(token_file, {'access_token': 'OLD', 'grant_type': auth.GRANT_CLIENT_CREDENTIALS, 'expires_at': 0})
    endpoint = TokenEndpoint([FakeResponse(200, {'access_token': 'FRESH', 'expires_in': 3600})])
    source = auth.make_token_source(token_file, endpoint)  # type: ignore[arg-type]  # синтетическая сессия

    assert source(False) == 'FRESH'
    assert (auth.load_token(token_file) or {})['access_token'] == 'FRESH'


def test_legacy_token_file_is_migrated(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Токен старого формата переносится в TOKEN_FILE в формате раздела 3.5, старый файл остаётся."""
    legacy = tmp_path / 'legacy.json'
    legacy_text = '{"access_token": "L", "expires_in": 100, "obtained_at": 50, "grant": "client_credentials"}'
    legacy.write_text(legacy_text, encoding='utf-8')
    monkeypatch.setattr(config, 'LEGACY_TOKEN_FILE', legacy)
    token_file = tmp_path / 'data' / 'token.json'

    token = auth.load_token(token_file)

    assert token is not None and token['expires_at'] == 150 and token['grant_type'] == 'client_credentials'
    assert token_file.is_file() and legacy.is_file()


@pytest.mark.skipif(sys.platform.startswith('win'), reason='права 0o600 проверяются только на POSIX')
def test_token_file_has_mode_600(tmp_path: Path) -> None:
    """Файл токенов доступен только владельцу (POSIX)."""
    token_file = tmp_path / 'token.json'

    auth.save_token(token_file, {'access_token': 'X'})

    assert os.stat(token_file).st_mode & 0o777 == 0o600
