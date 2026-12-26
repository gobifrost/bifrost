"""CSRF follows the credential selected by HTTP authentication."""

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.middleware.base import BaseHTTPMiddleware

from src.core.csrf import CSRFMiddleware
from src.core.security import create_access_token, create_embed_access_token


@pytest.fixture
def client():
    app = FastAPI()
    app.add_middleware(CSRFMiddleware)

    @app.api_route('/{path:path}', methods=['GET', 'POST'])
    async def endpoint(path: str):
        return {'ok': True}

    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture
def tokens():
    return {
        'human': create_access_token({'sub': 'human'}),
        'marker': create_access_token({'sub': 'subject', 'impersonation_session_id': 'session'}),
        'embed': create_embed_access_token(
            embed_kind='form', grant='public', resource_id='form', org_id=None
        ),
    }


def test_browser_access_requires_matching_csrf(client, tokens):
    cookies = {'access_token': tokens['human'], 'csrf_token': 'same'}
    assert client.post('/api/example', cookies=cookies, headers={'X-CSRF-Token': 'same'}).status_code == 200
    assert client.post('/api/example', cookies=cookies, headers={'X-CSRF-Token': 'other'}).status_code == 403


def test_browser_credential_precedence(client, tokens):
    cookies = {'access_token': tokens['human'], 'embed_token': tokens['embed']}
    assert client.post('/api/example', cookies=cookies).status_code == 403
    cookies['impersonation_token'] = tokens['marker']
    headers = {'Authorization': f"Bearer {tokens['human']}"}
    assert client.post('/api/example', cookies=cookies, headers=headers).status_code == 403
    cookies['csrf_token'] = 'same'
    headers['X-CSRF-Token'] = 'same'
    assert client.post('/api/example', cookies=cookies, headers=headers).status_code == 200


def test_explicit_and_embed_credentials(client, tokens):
    assert client.post('/api/example', cookies={'embed_token': tokens['embed']}).status_code == 200
    cookies = {'impersonation_token': tokens['marker']}
    assert client.post('/api/example', cookies=cookies, headers={'Authorization': f"Bearer {tokens['embed']}"}).status_code == 200
    assert client.post('/api/example', headers={'Authorization': f"Bearer {tokens['human']}"}).status_code == 200
    assert client.post('/api/endpoints/example', headers={'X-Bifrost-Key': 'key'}).status_code == 200


def test_invalid_authorization_does_not_override_cookie(client, tokens):
    assert client.post('/api/example', cookies={'access_token': tokens['human']}, headers={'Authorization': 'Basic example'}).status_code == 403
    assert client.post('/api/example', cookies={'access_token': tokens['human']}, headers={'X-Bifrost-Key': 'key'}).status_code == 403


def test_safe_and_exempt_paths(client, tokens):
    cookies = {'access_token': tokens['human']}
    assert client.get('/api/example', cookies=cookies).status_code == 200
    assert client.post('/auth/login', cookies=cookies).status_code == 200


def test_runtime_bearer_keeps_precedence_over_marker(client, tokens, monkeypatch):
    from src.core import auth

    decode = auth.decode_token

    def decode_fixture(token, **kwargs):
        if token == 'synthetic-runtime':
            return {'credential_kind': 'runtime'}
        return decode(token, **kwargs)

    monkeypatch.setattr(auth, 'decode_token', decode_fixture)
    response = client.post(
        '/api/example',
        cookies={'impersonation_token': tokens['marker']},
        headers={'Authorization': 'Bearer synthetic-runtime'},
    )
    assert response.status_code == 200


def test_chunked_access_cookie_is_protected(client):
    import hashlib

    token = 'a' * 3600 + 'b'
    digest = hashlib.sha256(token.encode()).hexdigest()
    cookies = {'access_token': f'chunks.2.{digest}', 'access_token.0': token[:3600], 'access_token.1': token[3600:]}
    assert client.post('/api/example', cookies=cookies).status_code == 403


def _post(client, cookies, headers=None):
    # Send cookies as a header so each request carries exactly these cookies.
    client.cookies.clear()
    request_headers = dict(headers or {})
    request_headers['Cookie'] = '; '.join(f'{name}={value}' for name, value in cookies.items())
    return client.post('/api/workflows/execute', headers=request_headers).status_code


def test_bearer_presenting_the_marker_does_not_need_csrf(client, tokens):
    # A v2 App sends the impersonation token as its bearer on same-origin
    # fetches, so the browser also attaches the marker cookie with the same
    # value. A cross-site page cannot set Authorization, so this is not ambient
    # cookie authority.
    cookies = {'access_token': tokens['human'], 'impersonation_token': tokens['marker'], 'csrf_token': 'c'}
    assert _post(client, cookies, {'Authorization': f"Bearer {tokens['marker']}"}) == 200


def test_marker_cookie_still_needs_csrf_without_a_matching_bearer(client, tokens):
    marker = tokens['marker']
    other_marker = create_access_token({'sub': 'subject', 'impersonation_session_id': 'other'})
    cookies = {'access_token': tokens['human'], 'impersonation_token': marker, 'csrf_token': 'c'}
    assert _post(client, cookies) == 403
    for bearer in (tokens['human'], other_marker, 'garbage', marker[:-1], marker + 'x'):
        assert _post(client, cookies, {'Authorization': f'Bearer {bearer}'}) == 403, bearer
    for authorization in (f'Basic {marker}', f'Token {marker}', marker, 'Bearer'):
        assert _post(client, cookies, {'Authorization': authorization}) == 403, authorization

    # The marker in the access cookie is still cookie authority without a bearer,
    # and an empty marker never matches an empty bearer.
    assert _post(client, {'access_token': marker, 'impersonation_token': marker}) == 403
    assert _post(client, {'access_token': tokens['human'], 'impersonation_token': ''},
                 {'Authorization': 'Bearer '}) == 403


def test_an_unsafe_request_without_cookies_needs_no_proof_and_no_token_decode(client, monkeypatch):
    """Nothing ambient authorizes it, so the token it carries is left to authentication."""
    from src.core import auth

    def refuse(*_args, **_kwargs):
        raise AssertionError('decoded a token')

    monkeypatch.setattr(auth, 'decode_token', refuse)
    assert client.post('/api/example', headers={'Authorization': 'Bearer anything'}).status_code == 200
    assert client.post('/api/example').status_code == 200


def test_the_middleware_is_plain_asgi():
    """``BaseHTTPMiddleware`` costs every request a task and a response stream."""
    assert not issubclass(CSRFMiddleware, BaseHTTPMiddleware)


async def test_a_websocket_scope_passes_through():
    seen = []

    async def downstream(scope, receive, send):
        seen.append(scope['type'])

    async def unused(*_args):
        raise AssertionError('the middleware answered')

    await CSRFMiddleware(downstream)({'type': 'websocket', 'headers': []}, unused, unused)
    assert seen == ['websocket']
