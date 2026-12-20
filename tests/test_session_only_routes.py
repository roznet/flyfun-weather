"""Routes that need a signed-in session, API token lifecycle, consent page, Origin log.

Admin, minting and revoking API tokens, the account export and clearing linked
Autorouter credentials accept the web cookie or the apps' session JWT, never an
``ff_`` API token (manual or a connected app's). Token creation goes through
flyfun-common's ``issue_api_token``: a one-year expiry, a live-token cap (409)
and a daily creation limit (429). Disconnecting a connected app revokes its
refresh token too. Runs with production auth (no user override).
"""

from __future__ import annotations

import hashlib
import json
import logging
from datetime import datetime, timedelta, timezone

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from sqlalchemy.orm import sessionmaker
from starlette.requests import Request

from flyfun_common.admin import generate_api_token, hash_token
from flyfun_common.auth import COOKIE_NAME, create_token
from flyfun_common.db import get_db
from flyfun_common.db.models import ApiTokenRow, UserPreferencesRow, UserRow
from flyfun_common.oauth.models import OAuthClientRow, OAuthRefreshTokenRow
from weatherbrief.api.app import OAUTH_TRUSTED_REDIRECT_HOSTS, create_app

TEST_SECRET = "test-secret-long-enough-for-hs256-signing"
ADMIN_EMAIL = "admin@example.com"
ADMIN_ID = "admin-session-001"
PILOT_ID = "pilot-session-001"


@pytest.fixture
def db_session():
    from conftest import make_app_engine

    engine = make_app_engine()
    TestSession = sessionmaker(bind=engine)
    with TestSession() as session:
        session.add(UserRow(
            id=ADMIN_ID, provider="google", provider_sub="goog-admin-s",
            email=ADMIN_EMAIL, display_name="Admin", approved=True,
        ))
        session.add(UserRow(
            id=PILOT_ID, provider="google", provider_sub="goog-pilot-s",
            email="pilot@example.com", display_name="Pilot", approved=True,
        ))
        session.flush()
        session.add(UserPreferencesRow(user_id=ADMIN_ID))
        session.add(UserPreferencesRow(user_id=PILOT_ID))
        session.commit()
    yield TestSession
    engine.dispose()


@pytest.fixture
def app(db_session, tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("ENVIRONMENT", "production")
    monkeypatch.setenv("JWT_SECRET", TEST_SECRET)
    monkeypatch.setenv("ADMIN_EMAILS", ADMIN_EMAIL)
    app = create_app()

    def _override_get_db():
        session = db_session()
        try:
            yield session
            session.commit()
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()

    app.dependency_overrides[get_db] = _override_get_db
    return app


@pytest.fixture
def client(app):
    return TestClient(app, raise_server_exceptions=False)


def _session_jwt(user_id: str, email: str) -> str:
    return create_token(user_id, email, "Name", TEST_SECRET)


def _cookie(user_id: str = PILOT_ID, email: str = "pilot@example.com") -> dict:
    return {COOKIE_NAME: _session_jwt(user_id, email)}


def _bearer(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


def _add_api_token(db_session, user_id: str, *, scope=None, client_id=None) -> tuple[int, str]:
    plaintext = generate_api_token()
    with db_session() as s:
        row = ApiTokenRow(
            user_id=user_id, token_hash=hash_token(plaintext), name="script",
            scope=scope, oauth_client_id=client_id,
        )
        s.add(row)
        s.commit()
        return row.id, plaintext


# --- Admin ----------------------------------------------------------------


@pytest.mark.parametrize("scope", [None, "mcp"])
def test_admin_route_refuses_admin_api_token(client, db_session, scope):
    _, token = _add_api_token(db_session, ADMIN_ID, scope=scope)
    resp = client.get("/api/admin/users", headers=_bearer(token))
    assert resp.status_code == 403


def test_admin_route_accepts_admin_session_cookie_and_jwt(client):
    resp = client.get("/api/admin/users", cookies=_cookie(ADMIN_ID, ADMIN_EMAIL))
    assert resp.status_code == 200, resp.text
    resp = client.get(
        "/api/admin/users", headers=_bearer(_session_jwt(ADMIN_ID, ADMIN_EMAIL))
    )
    assert resp.status_code == 200, resp.text


def test_admin_route_refuses_non_admin_session(client):
    assert client.get("/api/admin/users", cookies=_cookie()).status_code == 403


def _route_calls(dependant, targets) -> bool:
    return any(
        sub.call in targets or _route_calls(sub, targets)
        for sub in dependant.dependencies
    )


def test_every_admin_route_requires_admin(app):
    """Each /api/admin route resolves require_admin (or profiles' wrapper of it)."""
    from flyfun_common.db.deps import _iter_route_dependants
    from weatherbrief.api.admin import require_admin
    from weatherbrief.api.profiles import _require_admin

    # Not admin routes by session: the emailed one-click approval link is
    # signed, and the node usage upload takes only a usage:ingest service token.
    not_session_routes = {
        "GET /api/admin/approve/{user_id}",
        "GET /api/admin/usage/ingest/watermark",
        "POST /api/admin/usage/ingest",
    }
    unguarded = [
        label
        for label, dependant in _iter_route_dependants(app.routes)
        if label.split(" ", 1)[1].startswith("/api/admin")
        and label not in not_session_routes
        and not _route_calls(dependant, {require_admin, _require_admin})
    ]
    assert unguarded == []


def _request(headers: dict[str, str]) -> Request:
    raw = [(k.lower().encode(), v.encode()) for k, v in headers.items()]
    return Request({
        "type": "http", "method": "POST", "path": "/api/flights",
        "headers": raw, "query_string": b"",
    })


def test_admin_privileges_need_a_session(app, db_session):
    """Direct callers (force refresh, past-dated flights, Met Office charts)."""
    from weatherbrief.api.admin import admin_user_id, is_admin_request

    _, token = _add_api_token(db_session, ADMIN_ID)
    with db_session() as db:
        assert not is_admin_request(_request(_bearer(token)), db)
        with pytest.raises(HTTPException) as exc:
            admin_user_id(_request(_bearer(token)), db)
        assert exc.value.status_code == 403
        jwt_headers = _bearer(_session_jwt(ADMIN_ID, ADMIN_EMAIL))
        assert is_admin_request(_request(jwt_headers), db)
        assert admin_user_id(_request(jwt_headers), db) == ADMIN_ID


# --- Token creation -----------------------------------------------------------


def test_token_creation_refuses_api_token(client, db_session):
    _, token = _add_api_token(db_session, PILOT_ID, scope="mcp")
    resp = client.post("/api/tokens", json={"name": "more"}, headers=_bearer(token))
    assert resp.status_code == 403


def test_token_creation_sets_one_year_expiry(client, db_session):
    before = datetime.now(timezone.utc)
    resp = client.post("/api/tokens", json={"name": "Claude Code"}, cookies=_cookie())
    assert resp.status_code == 201, resp.text
    body = resp.json()
    assert body["token"].startswith("ff_")
    expires = datetime.fromisoformat(body["expires_at"])
    assert timedelta(days=364) < expires - before < timedelta(days=366)

    with db_session() as s:
        row = s.get(ApiTokenRow, body["id"])
        assert row.expires_at is not None

    listed = client.get("/api/tokens", cookies=_cookie()).json()
    assert [t["expires_at"] for t in listed] == [body["expires_at"]]
    assert listed[0]["connected_app"] is False

    # The new token authenticates ordinary API calls.
    assert client.get("/api/flights", headers=_bearer(body["token"])).status_code == 200


def test_token_creation_caps_live_tokens(client):
    for i in range(5):
        assert client.post("/api/tokens", json={"name": f"t{i}"}, cookies=_cookie()).status_code == 201
    resp = client.post("/api/tokens", json={"name": "t5"}, cookies=_cookie())
    assert resp.status_code == 409
    assert "Revoke one first" in resp.json()["detail"]


def test_token_creation_daily_limit(client, db_session):
    with db_session() as s:
        for i in range(10):
            s.add(ApiTokenRow(
                user_id=PILOT_ID, token_hash=hash_token(generate_api_token()),
                name=f"old{i}", revoked=True,
            ))
        s.commit()
    resp = client.post("/api/tokens", json={"name": "again"}, cookies=_cookie())
    assert resp.status_code == 429
    assert "tomorrow" in resp.json()["detail"]


# --- Revocation ---------------------------------------------------------------


def test_revocation_refuses_api_token(client, db_session):
    token_id, _ = _add_api_token(db_session, PILOT_ID)
    _, other = _add_api_token(db_session, PILOT_ID)
    resp = client.delete(f"/api/tokens/{token_id}", headers=_bearer(other))
    assert resp.status_code == 403


def _add_connected_app(db_session, client_id: str) -> tuple[int, str, str]:
    """An OAuth client with one access token and its refresh token."""
    access = generate_api_token()
    with db_session() as s:
        s.add(OAuthClientRow(
            id=client_id, client_secret_hash="x", client_name="Claude",
            redirect_uris_json=json.dumps(["https://claude.ai/api/mcp/auth_callback"]),
        ))
        row = ApiTokenRow(
            user_id=PILOT_ID, token_hash=hash_token(access), name="Claude",
            scope="mcp", oauth_client_id=client_id,
        )
        s.add(row)
        refresh_hash = hashlib.sha256(b"refresh-" + client_id.encode()).hexdigest()
        s.add(OAuthRefreshTokenRow(
            token_hash=refresh_hash, client_id=client_id, user_id=PILOT_ID,
            access_token_hash=row.token_hash, scope="mcp",
        ))
        s.commit()
        return row.id, access, refresh_hash


def test_disconnecting_connected_app_revokes_its_refresh_token(client, db_session):
    token_id, access, refresh_hash = _add_connected_app(db_session, "client-claude")

    listed = client.get("/api/tokens", cookies=_cookie()).json()
    assert [t["connected_app"] for t in listed] == [True]

    resp = client.delete(f"/api/tokens/{token_id}", cookies=_cookie())
    assert resp.status_code == 204

    with db_session() as s:
        assert s.get(ApiTokenRow, token_id).revoked
        refresh = s.query(OAuthRefreshTokenRow).filter_by(token_hash=refresh_hash).one()
        assert refresh.revoked
    assert client.get("/api/flights", headers=_bearer(access)).status_code == 401


def test_revoking_manual_token(client, db_session):
    token_id, token = _add_api_token(db_session, PILOT_ID)
    assert client.delete(f"/api/tokens/{token_id}", cookies=_cookie()).status_code == 204
    assert client.get("/api/flights", headers=_bearer(token)).status_code == 401


def test_admin_token_revocation_cascades(client, db_session):
    token_id, _, refresh_hash = _add_connected_app(db_session, "client-other")
    resp = client.delete(
        f"/api/admin/agents/{PILOT_ID}/tokens/{token_id}",
        cookies=_cookie(ADMIN_ID, ADMIN_EMAIL),
    )
    assert resp.status_code == 200, resp.text
    with db_session() as s:
        refresh = s.query(OAuthRefreshTokenRow).filter_by(token_hash=refresh_hash).one()
        assert refresh.revoked


# --- Account export and linked credentials -------------------------------------


def test_account_export_needs_a_session(client, db_session):
    _, token = _add_api_token(db_session, PILOT_ID, scope="mcp")
    assert client.get("/api/account/export", headers=_bearer(token)).status_code == 403
    assert client.get("/api/account/export", cookies=_cookie()).status_code == 200


def test_clearing_autorouter_credentials_needs_a_session(client, db_session):
    _, token = _add_api_token(db_session, PILOT_ID)
    assert client.delete("/api/user/preferences/autorouter", headers=_bearer(token)).status_code == 403
    assert client.delete("/api/user/preferences/autorouter", cookies=_cookie()).status_code == 204


def test_autorouter_unlink_needs_a_session(client, db_session):
    _, token = _add_api_token(db_session, PILOT_ID)
    assert client.post("/autorouter/unlink", headers=_bearer(token)).status_code == 403


# --- Consent page ----------------------------------------------------------------


def test_trusted_redirect_hosts_list():
    assert "claude.ai" in OAUTH_TRUSTED_REDIRECT_HOSTS
    # Subdomains of a listed host are trusted: a bare user-content domain must not be listed.
    assert "googleusercontent.com" not in OAUTH_TRUSTED_REDIRECT_HOSTS


@pytest.mark.parametrize(
    ("redirect_uri", "labelled_unverified"),
    [
        ("https://claude.ai/api/mcp/auth_callback", False),
        ("https://oauth-redirect.googleusercontent.com/r/project", False),
        ("https://example.com/callback", True),
    ],
)
def test_consent_page_labels_unknown_connectors(client, db_session, redirect_uri, labelled_unverified):
    with db_session() as s:
        s.add(OAuthClientRow(
            id="client-consent", client_secret_hash="x", client_name="Some App",
            redirect_uris_json=json.dumps([redirect_uri]),
        ))
        s.commit()
    resp = client.get(
        "/oauth/authorize",
        params={
            "response_type": "code", "client_id": "client-consent",
            "redirect_uri": redirect_uri, "scope": "mcp", "state": "s",
            "code_challenge": "c" * 43, "code_challenge_method": "S256",
        },
        cookies=_cookie(),
    )
    assert resp.status_code == 200, resp.text
    assert ("Unverified app" in resp.text) is labelled_unverified


# --- Origin check ---------------------------------------------------------------------


@pytest.mark.parametrize("origin", ["https://other.example", "https://maps.flyfun.aero", "null"])
def test_origin_check_refuses_cross_origin_cookie_posts(client, caplog, origin):
    with caplog.at_level(logging.WARNING, logger="flyfun_common.auth.origin"):
        resp = client.post(
            "/api/tokens", json={"name": "cross"}, cookies=_cookie(),
            headers={"Origin": origin},
        )
    assert resp.status_code == 403, resp.text
    assert resp.json()["detail"] == "Cross-origin request refused"
    assert any("Refused cross-origin" in r.getMessage() for r in caplog.records)


def test_origin_check_ignores_bearer_clients(client, caplog):
    jwt = _session_jwt(PILOT_ID, "pilot@example.com")
    with caplog.at_level(logging.WARNING, logger="flyfun_common.auth.origin"):
        resp = client.post(
            "/api/tokens", json={"name": "app"}, headers={
                **_bearer(jwt), "Origin": "https://other.example",
            },
        )
    assert resp.status_code == 201, resp.text
    assert not any("cross-origin" in r.getMessage() for r in caplog.records)


def test_origin_check_passes_same_origin(client, caplog):
    with caplog.at_level(logging.WARNING, logger="flyfun_common.auth.origin"):
        resp = client.post(
            "/api/tokens", json={"name": "same"}, cookies=_cookie(),
            headers={"Origin": "http://testserver"},
        )
    assert resp.status_code == 201, resp.text
    assert not any("cross-origin" in r.getMessage() for r in caplog.records)
