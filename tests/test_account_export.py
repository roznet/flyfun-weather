"""Tests for /api/account/export (GDPR data portability) and mask_email."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import sessionmaker

from flyfun_common.db import current_user_id, get_db, DEV_USER_ID
from flyfun_common.db.deps import require_first_party_session
from flyfun_common.db.models import (
    ApiTokenRow,
    AppUserHandleRow,
    Base,
    DonationRow,
    UserPreferencesRow,
    UserRow,
)
from flyfun_common.oauth.models import OAuthRefreshTokenRow
from weatherbrief.api.account_export import _NOT_EXPORTED, _USER_SECTIONS
from weatherbrief.api.admin import require_admin
from weatherbrief.api.app import create_app
from weatherbrief.db.models import (
    DeviceTokenRow,
    FeedbackRow,
    FlightRow,
    FlightTripRow,
    UserAircraftRow,
)
from weatherbrief.privacy import mask_email


# ---------------------------------------------------------------------------
# mask_email
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("raw,expected", [
    ("brice.rosenzweig@gmail.com", "b***@gmail.com"),
    ("a@x.com", "a***@x.com"),
    ("@nolocal.com", "***@nolocal.com"),
    ("notanemail", "n***"),
    ("", "<empty>"),
])
def test_mask_email_single(raw, expected):
    assert mask_email(raw) == expected


def test_mask_email_none():
    assert mask_email(None) == "<none>"


def test_mask_email_iterable():
    assert mask_email(["x@a.com", "y@b.com"]) == "x***@a.com, y***@b.com"


def test_mask_email_does_not_leak_local_part():
    masked = mask_email("johnsmith@example.com")
    assert "johnsmith" not in masked
    assert masked == "j***@example.com"


# ---------------------------------------------------------------------------
# Export endpoint
# ---------------------------------------------------------------------------

@pytest.fixture
def app_db():
    from conftest import make_app_engine
    engine = make_app_engine()
    TestSession = sessionmaker(bind=engine)
    s = TestSession()
    s.add(UserRow(
        id=DEV_USER_ID, provider="google", provider_sub="secret-sub-123",
        email="dev@localhost", display_name="Dev", approved=True,
    ))
    s.flush()  # ensure the user row exists before FK-dependent rows
    s.add(UserPreferencesRow(
        user_id=DEV_USER_ID,
        setup_completed=True,
        encrypted_creds_json="SUPER_SECRET_ENCRYPTED_BLOB",
        app_prefs_json='{"locale": "en", "units_region": "europe"}',
    ))
    s.add(UserAircraftRow(user_id=DEV_USER_ID, icao_type="SR22", tail_number="N123AB"))
    s.add(FeedbackRow(
        user_id=DEV_USER_ID, category="general", comment="Great app", contact_ok=True,
        ai_analysis="INTERNAL AI NOTES", triage_prompt="INTERNAL PROMPT",
    ))
    s.add(DeviceTokenRow(
        user_id=DEV_USER_ID, token="SECRET_PUSH_TOKEN", environment="production",
    ))
    s.add(FlightTripRow(
        id="trip1", user_id=DEV_USER_ID, name="Summer tour", notes="Pack the life jackets",
        refresh_state_json='{"internal": true}',
    ))
    s.add(ApiTokenRow(user_id=DEV_USER_ID, token_hash="SECRET_API_TOKEN_HASH", name="My script"))
    s.add(OAuthRefreshTokenRow(
        token_hash="SECRET_REFRESH_HASH", access_token_hash="SECRET_ACCESS_HASH",
        client_id="client-1", user_id=DEV_USER_ID,
    ))
    s.add(DonationRow(
        user_id=DEV_USER_ID, service="weather", amount=10.0, currency="GBP",
        amount_usd=12.7, fx_rate=1.27, provider_ref="cs_test_123",
    ))
    s.commit()
    s.close()
    yield TestSession
    engine.dispose()


@pytest.fixture
def client(app_db, tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("ENVIRONMENT", "production")
    monkeypatch.setenv("JWT_SECRET", "test")
    app = create_app()

    def _override_get_db():
        s = app_db()
        try:
            yield s
            s.commit()
        except Exception:
            s.rollback()
            raise
        finally:
            s.close()

    app.dependency_overrides[get_db] = _override_get_db
    app.dependency_overrides[current_user_id] = lambda: DEV_USER_ID
    # The export needs a signed-in session; who may call it is covered in
    # test_session_only_routes.py, these tests are about its content.
    app.dependency_overrides[require_first_party_session] = lambda: DEV_USER_ID
    app.dependency_overrides[require_admin] = lambda: DEV_USER_ID
    return TestClient(app, raise_server_exceptions=False)


def test_export_returns_json_attachment(client):
    resp = client.get("/api/account/export")
    assert resp.status_code == 200
    cd = resp.headers.get("content-disposition", "")
    assert "attachment" in cd and ".json" in cd


def test_export_contains_all_sections(client):
    data = client.get("/api/account/export").json()
    for key in (
        "account", "preferences", "aircraft", "flight_profiles", "flights",
        "feedback", "usage", "pireps", "device_registrations",
        "format_version", "exported_at", "user_id", *_USER_SECTIONS,
    ):
        assert key in data, f"missing section {key}"
    assert data["account"]["email"] == "dev@localhost"
    assert data["aircraft"][0]["icao_type"] == "SR22"
    assert data["feedback"][0]["comment"] == "Great app"


def test_export_parses_json_columns(client):
    data = client.get("/api/account/export").json()
    # app_prefs_json must be a parsed object, not a JSON-encoded string.
    assert isinstance(data["preferences"]["app_prefs_json"], dict)
    assert data["preferences"]["app_prefs_json"]["units_region"] == "europe"


def test_export_excludes_secrets_and_internals(client):
    body = client.get("/api/account/export").text
    data = client.get("/api/account/export").json()
    # Encrypted credentials must never appear.
    assert "SUPER_SECRET_ENCRYPTED_BLOB" not in body
    assert "encrypted_creds_json" not in data["preferences"]
    # OAuth provider_sub and session-invalidation timestamp are internal.
    assert "provider_sub" not in data["account"]
    assert "tokens_valid_after" not in data["account"]
    # Push token value is a credential.
    assert "SECRET_PUSH_TOKEN" not in body
    assert all("token" not in d for d in data["device_registrations"])
    # AI-triage internals are not the user's personal data.
    assert "INTERNAL AI NOTES" not in body
    assert "ai_analysis" not in data["feedback"][0]
    assert "triage_prompt" not in data["feedback"][0]
    # Token hashes are credentials; trip refresh-driver state is internal.
    for secret in ("SECRET_API_TOKEN_HASH", "SECRET_REFRESH_HASH", "SECRET_ACCESS_HASH"):
        assert secret not in body
    assert "refresh_state_json" not in data["trips"][0]


def test_export_includes_user_authored_and_linked_records(client):
    data = client.get("/api/account/export").json()
    assert data["trips"][0]["name"] == "Summer tour"
    assert data["trips"][0]["notes"] == "Pack the life jackets"
    assert data["api_tokens"][0]["name"] == "My script"
    assert data["connected_apps"][0]["client_id"] == "client-1"
    assert data["donations"][0]["amount"] == 10.0


def test_app_sign_ins_are_exported_without_their_handle(client, app_db):
    s = app_db()
    s.add(AppUserHandleRow(handle="ab" * 32, app="boarding", user_id=DEV_USER_ID))
    s.add(AppUserHandleRow(handle="cd" * 32, app="boarding", user_id="someone-else"))
    s.commit()
    s.close()
    resp = client.get("/api/account/export")
    assert resp.status_code == 200
    [row] = resp.json()["app_sign_ins"]
    assert row["app"] == "boarding" and row["created_at"]
    assert "ab" * 32 not in resp.text and "cd" * 32 not in resp.text


def test_every_user_linked_table_is_exported_or_exempted():
    """A new table carrying ``user_id`` must be added to the export.

    Either list it in ``_USER_SECTIONS`` or, if it genuinely holds nothing the
    user should get back, in ``_NOT_EXPORTED`` with a reason (GDPR Art. 15/20).
    """
    import weatherbrief.db.models  # noqa: F401 — register all tables on Base

    handled = {"users", "user_preferences", "flights"}
    handled |= {m.__tablename__ for m in _USER_SECTIONS.values()}
    handled |= set(_NOT_EXPORTED)
    user_linked = {
        t.name for t in Base.metadata.tables.values() if "user_id" in t.c
    }
    missing = user_linked - handled
    assert not missing, (
        f"user-linked tables not in the account export: {sorted(missing)} — add "
        "them to _USER_SECTIONS or _NOT_EXPORTED in api/account_export.py"
    )


def test_export_requires_existing_user(client, app_db):
    # Wipe the user; export should 401 rather than emit a half-empty document.
    s = app_db()
    s.query(UserRow).delete()
    s.commit()
    s.close()
    resp = client.get("/api/account/export")
    assert resp.status_code == 401
