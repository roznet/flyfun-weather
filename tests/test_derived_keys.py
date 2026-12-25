"""Each signature has its own key, derived from JWT_SECRET (flyfun-common ``derive_secret``)."""

from __future__ import annotations

import hashlib
import hmac
from datetime import datetime, timezone

import pytest
from fastapi import HTTPException

from weatherbrief.db.models import BriefingPackRow
from weatherbrief.storage import flights

SECRET = "a-test-secret-0123456789abcdef0123456789"


@pytest.fixture(autouse=True)
def _secret(monkeypatch):
    monkeypatch.setenv("ENVIRONMENT", "production")
    monkeypatch.setenv("JWT_SECRET", SECRET)
    monkeypatch.delenv("JWT_SECRET_ACCEPTED", raising=False)


def _pack() -> BriefingPackRow:
    # Naive, as MySQL gives it back
    return BriefingPackRow(flight_id="f1", days_out=2, artifact_path="/data/packs/u/f1/x", assessment="GREEN",
                           fetch_timestamp=datetime(2026, 12, 1, 6))


def _old_hmac(row, ts) -> str:
    """As written up to December 2026."""
    msg = (f"{row.flight_id}|{ts}|{row.days_out}|{row.assessment}|{row.artifact_path}|"
           f"{row.model_init_times_json}|{row.grib_init_times_json}")
    key = hashlib.sha256(f"pack-integrity:{SECRET}".encode()).digest()
    return hmac.new(key, msg.encode(), hashlib.sha256).hexdigest()


def test_pack_hmac_new_and_older_rows_verify():
    row = _pack()
    row.integrity_hmac = flights._compute_pack_hmac(row)
    assert flights._verify_pack_hmac(row)
    naive = row.fetch_timestamp
    for ts in (naive, naive.replace(tzinfo=timezone.utc)):
        old = _old_hmac(row, ts)
        assert old != flights._compute_pack_hmac(row)
        row.integrity_hmac = old
        assert flights._verify_pack_hmac(row)


@pytest.mark.parametrize("sign", [flights._compute_pack_hmac, lambda r: _old_hmac(r, r.fetch_timestamp)])
def test_pack_hmac_refuses_a_changed_row(sign):
    row = _pack()
    row.integrity_hmac = sign(row)
    row.assessment = "RED"
    assert not flights._verify_pack_hmac(row)


def test_pack_key_of_a_secret_is_the_derived_key():
    """Fails if flyfun-common's derive_secret changes and the copy here doesn't."""
    assert flights._pack_hmac_key_of(SECRET) == flights._pack_hmac_key()


@pytest.mark.parametrize("sign", [
    flights._compute_pack_hmac,
    lambda r: _old_hmac(r, r.fetch_timestamp),
    lambda r: _old_hmac(r, r.fetch_timestamp.replace(tzinfo=timezone.utc)),
])
def test_pack_hmac_after_the_secret_is_replaced(monkeypatch, sign):
    row = _pack()
    row.integrity_hmac = sign(row)
    monkeypatch.setenv("JWT_SECRET", "the-new-" + SECRET)
    assert not flights._verify_pack_hmac(row)

    monkeypatch.setenv("JWT_SECRET_ACCEPTED", SECRET)
    assert flights._verify_pack_hmac(row)
    # New packs are signed with the new secret, never the accepted one
    assert flights._compute_pack_hmac(row) != row.integrity_hmac
    row.assessment = "RED"
    assert not flights._verify_pack_hmac(row)


def test_approval_link_needs_its_own_key():
    from urllib.parse import parse_qs, urlsplit

    from weatherbrief.api.admin import one_click_approve
    from weatherbrief.notify.admin_email import generate_approve_url

    class NoUser:
        def query(self, *a): return self
        def filter(self, *a): return self
        def first(self): return None

    def status(ts, sig):
        with pytest.raises(HTTPException) as e:
            one_click_approve(None, "u1", ts, sig, NoUser())
        return e.value.status_code

    q = parse_qs(urlsplit(generate_approve_url("u1", "https://x")).query)
    ts = q["ts"][0]
    assert status(ts, q["sig"][0]) == 404  # signature accepted, no such user
    with_jwt_secret = hmac.new(SECRET.encode(), f"approve:u1:{ts}".encode(), hashlib.sha256).hexdigest()
    assert status(ts, with_jwt_secret) == 403


def test_session_cookie_has_its_own_key(monkeypatch):
    from starlette.middleware.sessions import SessionMiddleware

    from flyfun_common.auth import session_middleware_secret
    from weatherbrief.api.app import create_app

    monkeypatch.setenv("ENVIRONMENT", "development")
    keys = [m.kwargs["secret_key"] for m in create_app().user_middleware if m.cls is SessionMiddleware]
    assert keys == [session_middleware_secret()]
    assert SECRET not in keys
