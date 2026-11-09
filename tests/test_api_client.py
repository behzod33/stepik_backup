"""Tests for the API client: retries, auth refresh, pagination, batching."""

from __future__ import annotations

import pytest

from api_client import ApiError, ForbiddenError, NotFoundError, StepikClient
from tests.conftest import FakeResponse, FakeSession


def make_client(settings, handler, tokens=None):
    tokens = tokens if tokens is not None else []

    def provider(force: bool) -> str:
        tokens.append(force)
        return "T2" if force else "T1"

    session = FakeSession(handler)
    sleeps: list[float] = []
    client = StepikClient(settings, token_provider=provider, session=session, sleep=sleeps.append)
    return client, session, sleeps


def test_pagination_follows_has_next(settings):
    def handler(call):
        page = int(dict(call["query"])["page"])
        return FakeResponse(200, {"meta": {"has_next": page < 3}, "items": [{"id": page}]})

    client, session, _ = make_client(settings, handler)
    assert [x["id"] for x in client.paginate("items")] == [1, 2, 3]
    assert len(session.calls) == 3


def test_get_by_ids_batches_and_keeps_order(settings):
    def handler(call):
        ids = [int(v) for k, v in call["query"] if k == "ids[]"]
        return FakeResponse(200, {"steps": [{"id": i} for i in reversed(ids)]})

    client, session, _ = make_client(settings, handler)
    ids = list(range(250, 0, -1))
    result = client.get_by_ids("steps", ids)
    assert [x["id"] for x in result] == ids
    assert len(session.calls) == 3  # 100 + 100 + 50


def test_rate_limiter_spaces_calls():
    from api_client import RateLimiter

    now = [0.0]
    slept: list[float] = []

    def fake_sleep(d: float) -> None:
        slept.append(d)
        now[0] += d

    limiter = RateLimiter(4, clock=lambda: now[0], sleep=fake_sleep)
    for _ in range(3):
        limiter.wait()
    assert slept == [0.25, 0.25]


def test_head_and_range_headers_passed(settings):
    seen = []

    def handler(call):
        seen.append((call["method"], call["headers"].get("Range")))
        return FakeResponse(206, {}, body=b"x")

    client, _, _ = make_client(settings, handler)
    client.head("https://cdn.stepik.net/a.mp4")
    client.download("https://cdn.stepik.net/a.mp4", {"Range": "bytes=10-"})
    assert seen == [("HEAD", None), ("GET", "bytes=10-")]


def test_retry_on_429_uses_retry_after(settings):
    responses = [FakeResponse(429, {}, headers={"Retry-After": "7"}), FakeResponse(200, {"ok": True})]
    client, _, sleeps = make_client(settings, lambda call: responses.pop(0))
    assert client.get_json("x") == {"ok": True}
    assert sleeps == [7.0]


def test_retry_on_5xx_then_gives_up(settings):
    client, session, sleeps = make_client(settings, lambda call: FakeResponse(503, {}))
    with pytest.raises(ApiError) as exc:
        client.get_json("x")
    assert exc.value.status == 503
    assert len(session.calls) == settings.max_retries + 1
    assert sleeps == sorted(sleeps)  # exponential growth


def test_401_triggers_token_refresh(settings):
    tokens: list[bool] = []

    def handler(call):
        if call["headers"].get("Authorization") == "Bearer T1" and not any(tokens[1:]):
            return FakeResponse(401, {})
        return FakeResponse(200, {"ok": 1})

    client, _, _ = make_client(settings, handler, tokens)
    assert client.get_json("x") == {"ok": 1}
    assert True in tokens  # forced refresh happened


@pytest.mark.parametrize("status,exc_type", [(403, ForbiddenError), (404, NotFoundError)])
def test_client_errors_are_typed(settings, status, exc_type):
    client, session, _ = make_client(settings, lambda call: FakeResponse(status, {}))
    with pytest.raises(exc_type):
        client.get_json("x")
    assert len(session.calls) == 1  # no retry


def test_auth_header_not_sent_to_foreign_hosts(settings):
    client, session, _ = make_client(settings, lambda call: FakeResponse(200, {}, body=b"img"))
    client.download("https://example.com/pic.png")
    client.download("https://stepik.org/media/pic.png")
    assert "Authorization" not in session.calls[0]["headers"]
    assert session.calls[1]["headers"]["Authorization"] == "Bearer T1"


def test_current_user_rejects_guest(settings):
    client, _, _ = make_client(settings, lambda call: FakeResponse(200, {"profiles": [{"id": 1, "is_guest": True}]}))
    with pytest.raises(ApiError):
        client.current_user()
