"""Within a request, ``decode_token`` verifies each token string once."""

from __future__ import annotations

import contextvars
from datetime import timedelta
from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI

from src.core import security
from src.core.app_wiring import install_request_context_middleware
from src.core.security import create_access_token, decode_token, verify_tokens_once


@pytest.fixture
def verifications(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    calls: list[str] = []
    verify = security._verify

    def counting(token: str):
        calls.append(token)
        return verify(token)

    monkeypatch.setattr(security, "_verify", counting)
    return calls


def _token(expires_delta: timedelta | None = None) -> str:
    return create_access_token(
        {"sub": str(uuid4()), "email": "p@x.example"}, expires_delta=expires_delta
    )


def test_a_token_is_verified_once_in_a_request(verifications: list[str]) -> None:
    token = _token()

    with verify_tokens_once():
        first = decode_token(token, expected_type="access")
        second = decode_token(token, expected_type="access")
        untyped = decode_token(token)

    assert first is not None
    assert first == second == untyped
    assert verifications == [token]


def test_a_remembered_token_still_has_its_type_checked(verifications: list[str]) -> None:
    token = _token()

    with verify_tokens_once():
        assert decode_token(token, expected_type="access") is not None
        assert decode_token(token, expected_type="refresh") is None


def test_a_refused_token_stays_refused(verifications: list[str]) -> None:
    with verify_tokens_once():
        assert decode_token("not-a-token") is None
        assert decode_token("not-a-token") is None

    assert verifications == ["not-a-token"]


def test_a_remembered_token_is_refused_once_it_expires(
    verifications: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    token = _token(timedelta(minutes=5))

    with verify_tokens_once():
        assert decode_token(token) is not None
        later = security._now() + timedelta(minutes=6).total_seconds()
        monkeypatch.setattr(security, "_now", lambda: later)
        assert decode_token(token) is None


def test_a_task_that_outlives_the_request_verifies_afresh(verifications: list[str]) -> None:
    token = _token()

    with verify_tokens_once():
        inherited = contextvars.copy_context()
        decode_token(token)
    inherited.run(decode_token, token)

    assert verifications == [token, token]


def test_outside_a_request_every_call_verifies(verifications: list[str]) -> None:
    token = _token()

    decode_token(token)
    decode_token(token)

    assert verifications == [token, token]


def test_each_caller_gets_its_own_payload() -> None:
    token = create_access_token(
        {"sub": str(uuid4()), "email": "p@x.example", "prefs": {"tags": ["a"]}}
    )

    with verify_tokens_once():
        payload = decode_token(token)
        assert payload is not None
        payload["sub"] = "changed"
        payload["prefs"]["tags"].append("b")
        again = decode_token(token)

    assert again is not None
    assert again["sub"] != "changed"
    assert again["prefs"] == {"tags": ["a"]}


async def test_a_request_through_the_middleware_verifies_its_token_once(
    verifications: list[str],
) -> None:
    app = FastAPI()
    install_request_context_middleware(app)

    @app.get("/__test__/twice")
    async def _twice():
        return [decode_token(token, expected_type="access") is not None for _ in range(2)]

    token = _token()
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.get("/__test__/twice", headers={"Authorization": f"Bearer {token}"})

    assert response.json() == [True, True]
    assert verifications == [token]
