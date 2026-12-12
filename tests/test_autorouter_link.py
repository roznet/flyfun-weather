"""Autorouter linking through the weatherbrief app (#625).

The flow itself lives in flyfun-common; these check it is wired up here the
way both clients rely on: the iOS app's ticket → autorouter.aero → back to
``flyfunweather://``, and the web picker's ``next`` → back to the flights page.
Runs with production settings, so the session cookie is the real https-only
one the OAuth state rides on. The user signs in with a real session cookie:
linking and unlinking need a signed-in session, which an overridden
``current_user_id`` would not exercise.
"""

from __future__ import annotations

from urllib.parse import parse_qs, urlsplit

import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient

from sqlalchemy.orm import sessionmaker

from flyfun_common import autorouter as autorouter_module
from flyfun_common.auth import COOKIE_NAME, create_token
from flyfun_common.db import get_db
from flyfun_common.db.models import UserRow
from weatherbrief.api.app import create_app

TEST_SECRET = "test-secret-long-enough-for-hs256-signing"
USER_ID = "pilot-autorouter-001"


@pytest.fixture
def linked(monkeypatch):
    """Record tokens instead of storing them; fake Autorouter's token endpoint."""
    stored: dict = {}

    class _FakeResponse:
        status_code = 200
        text = ""

        def json(self):
            return {"access_token": "ar-token"}

    class _FakeAsyncClient:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def post(self, url, data=None):
            stored["redirect_uri"] = data["redirect_uri"]
            return _FakeResponse()

    monkeypatch.setattr(autorouter_module.httpx, "AsyncClient", _FakeAsyncClient)
    monkeypatch.setattr(
        autorouter_module, "_store_token",
        lambda db, user_id, token: stored.update(user_id=user_id, token=token["access_token"]),
    )
    return stored


@pytest.fixture
def client(tmp_path, monkeypatch):
    from conftest import make_app_engine

    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("ENVIRONMENT", "production")
    monkeypatch.setenv("JWT_SECRET", TEST_SECRET)
    monkeypatch.setenv("AUTOROUTER_CLIENT_ID", "flyfun_weather")
    monkeypatch.setenv("AUTOROUTER_CLIENT_SECRET", "secret")
    # The app-path link code encrypts the token, which production requires a
    # real key for; set one here rather than relying on a developer's .env.
    monkeypatch.setenv("CREDENTIAL_ENCRYPTION_KEY", Fernet.generate_key().decode())

    engine = make_app_engine()
    TestSession = sessionmaker(bind=engine)
    with TestSession() as session:
        session.add(UserRow(
            id=USER_ID, provider="google", provider_sub="goog-ar",
            email="pilot@example.com", display_name="Pilot", approved=True,
        ))
        session.commit()

    def _override_get_db():
        session = TestSession()
        try:
            yield session
            session.commit()
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()

    app = create_app()
    app.dependency_overrides[get_db] = _override_get_db
    test_client = TestClient(app, base_url="https://testserver", raise_server_exceptions=False)
    test_client.cookies.set(
        COOKIE_NAME, create_token(USER_ID, "pilot@example.com", "Pilot", TEST_SECRET)
    )
    yield test_client
    engine.dispose()


def _authorize_state(resp) -> str:
    assert resp.status_code == 302, resp.text
    location = resp.headers["location"]
    assert location.startswith("https://www.autorouter.aero/authorize"), location
    query = parse_qs(urlsplit(location).query)
    assert query["redirect_uri"] == ["https://testserver/auth/callback/autorouter"]
    return query["state"][0]


def test_ios_app_links_and_returns_to_the_app(client, linked):
    resp = client.post("/autorouter/link-ticket", json={"scheme": "flyfunweather"})
    assert resp.status_code == 200, resp.text
    url = resp.json()["url"]
    assert url.startswith("https://testserver/autorouter/link?ticket=")

    state = _authorize_state(client.get(url, follow_redirects=False))
    resp = client.get(
        f"/auth/callback/autorouter?code=abc&state={state}", follow_redirects=False
    )

    assert resp.status_code == 302
    location = resp.headers["location"]
    assert location.startswith("flyfunweather://autorouter/callback?status=authorized&code=")
    # Nothing stored until the app redeems the code with its own bearer.
    assert "user_id" not in linked

    code = parse_qs(urlsplit(location).query)["code"][0]
    resp = client.post("/autorouter/link-complete", json={"code": code})
    assert resp.status_code == 200, resp.text
    assert linked["user_id"] == USER_ID
    assert linked["token"] == "ar-token"


def test_ios_app_cannot_redeem_another_accounts_link(client, linked):
    """A link started from someone else's ticket must not land on their account."""
    from flyfun_common.auth.config import get_jwt_secret
    from flyfun_common.autorouter import create_link_code

    code = create_link_code("someone-else", {"access_token": "victim-token"}, get_jwt_secret())
    resp = client.post("/autorouter/link-complete", json={"code": code})
    assert resp.status_code == 403
    assert "user_id" not in linked


def test_web_picker_links_and_returns_to_the_flights_page(client, linked):
    state = _authorize_state(client.get("/autorouter/link?next=/", follow_redirects=False))
    resp = client.get(
        f"/auth/callback/autorouter?code=abc&state={state}", follow_redirects=False
    )

    assert resp.status_code == 302
    assert resp.headers["location"] == "/?autorouter=linked"
    assert linked["user_id"] == USER_ID
