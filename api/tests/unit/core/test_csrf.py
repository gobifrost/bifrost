"""CSRF follows the credential selected by HTTP authentication."""

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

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
