from fastapi import FastAPI
from fastapi.testclient import TestClient

from src.routers.magic_link_landing import router


def test_magic_link_landing_is_private_and_has_a_constrained_client() -> None:
    app = FastAPI()
    app.include_router(router)

    response = TestClient(app).get("/auth/magic-link")

    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store, max-age=0"
    assert response.headers["referrer-policy"] == "no-referrer"
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["content-security-policy"].startswith(
        "default-src 'none'; style-src 'unsafe-inline'; script-src 'sha256-"
    )
    assert "Continue to Bifrost" in response.text
    assert 'fetch("/auth/magic-link/presentation"' in response.text
    assert 'button.textContent = "Continue to " + displayName' in response.text
    assert "innerHTML" not in response.text
    assert 'fetch("/auth/magic-link/redeem"' in response.text
    assert "history.replaceState" in response.text
    assert "window.location.replace(safePath)" in response.text
    assert "console." not in response.text
