"""Tests for token handling and OAuth grants."""

from __future__ import annotations

import time
from urllib.parse import parse_qs, urlparse

import pytest

from auth import GRANT_CLIENT_CREDENTIALS, AuthError, StepikAuth, Token, TokenStore
from tests.conftest import FakeResponse
from utils import redact


class TokenSession:
    def __init__(self, responses):
        self.responses = list(responses)
        self.posts = []

    def post(self, url, data=None, auth=None, timeout=None):
        self.posts.append({"url": url, "data": data, "auth": auth})
        return self.responses.pop(0)


def test_token_expiry():
    token = Token(access_token="a", expires_in=3600, obtained_at=1000.0)
    assert not token.is_expired(now=1000.0 + 3000)
    assert token.is_expired(now=1000.0 + 3500)  # inside safety margin


def test_token_store_roundtrip(tmp_path):
    store = TokenStore(tmp_path / "s" / "token.json")
    assert store.load() is None
    store.save(Token(access_token="abc", refresh_token="r", obtained_at=5.0))
    loaded = store.load()
    assert loaded.access_token == "abc" and loaded.refresh_token == "r"


def test_authorize_url_contains_required_params(settings):
    url = StepikAuth(settings).build_authorize_url("st4te")
    q = parse_qs(urlparse(url).query)
    assert url.startswith("https://stepik.org/oauth2/authorize/")
    assert q["response_type"] == ["code"]
    assert q["client_id"] == ["cid"]
    assert q["redirect_uri"] == ["http://127.0.0.1:8765/callback"]
    assert q["state"] == ["st4te"]


def test_exchange_code_saves_token(settings):
    session = TokenSession([FakeResponse(200, {"access_token": "AT", "refresh_token": "RT", "expires_in": 36000})])
    auth = StepikAuth(settings, session=session)
    auth.exchange_code("the-code")
    assert session.posts[0]["data"]["grant_type"] == "authorization_code"
    assert session.posts[0]["auth"] == ("cid", "secret")
    assert TokenStore(settings.token_file).load().access_token == "AT"


def test_expired_token_is_refreshed(settings):
    store = TokenStore(settings.token_file)
    store.save(Token(access_token="old", refresh_token="RT", expires_in=10, obtained_at=time.time() - 1000))
    session = TokenSession([FakeResponse(200, {"access_token": "new", "expires_in": 36000})])
    auth = StepikAuth(settings, store=store, session=session)
    assert auth.get_access_token() == "new"
    assert session.posts[0]["data"] == {"grant_type": "refresh_token", "refresh_token": "RT"}
    assert store.load().refresh_token == "RT"  # kept when server omits it


def test_client_credentials_token_is_rerequested(settings):
    store = TokenStore(settings.token_file)
    store.save(Token(access_token="old", expires_in=10, obtained_at=0, grant=GRANT_CLIENT_CREDENTIALS))
    session = TokenSession([FakeResponse(200, {"access_token": "cc2", "expires_in": 36000})])
    auth = StepikAuth(settings, store=store, session=session)
    assert auth.get_access_token() == "cc2"
    assert session.posts[0]["data"] == {"grant_type": "client_credentials"}


def test_auto_grant_falls_back_to_client_credentials(settings):
    session = TokenSession(
        [
            FakeResponse(401, {"error": "unauthorized_client"}),
            FakeResponse(200, {"access_token": "cc", "expires_in": 36000}),
        ]
    )
    token = StepikAuth(settings, session=session).login(open_browser=False, grant="auto")
    assert token.grant == GRANT_CLIENT_CREDENTIALS
    assert session.posts[1]["data"]["grant_type"] == "client_credentials"


def test_invalid_client_is_reported(settings):
    session = TokenSession([FakeResponse(401, {"error": "invalid_client"})])
    with pytest.raises(AuthError):
        StepikAuth(settings, session=session).supports_authorization_code()


def test_failed_token_request_raises(settings):
    session = TokenSession([FakeResponse(400, {"error": "invalid_grant"})])
    with pytest.raises(AuthError):
        StepikAuth(settings, session=session).exchange_code("bad")


def test_missing_token_raises(settings):
    with pytest.raises(AuthError):
        StepikAuth(settings).get_access_token()


def test_redact_masks_secrets():
    text = "Authorization: Bearer abc.DEF-123 refresh_token=xyz callback?code=SECRET&state=S1"
    out = redact(text)
    for secret in ("abc.DEF-123", "xyz", "SECRET", "S1"):
        assert secret not in out
