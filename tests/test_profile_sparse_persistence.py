"""Server-side delete-semantics for sparse profile settings (#403 Part B).

``update_profile`` merged with ``dict.update()``, which can never remove a key —
so a client that prunes a value at its default could not shrink an already-dense
profile. The PUT endpoint now uses ``exclude_unset`` + null-means-delete:

* a key the client omits entirely is left untouched (partial-writer safe);
* a key sent explicitly as ``null`` is deleted (follow the default);
* any other value replaces.
"""

from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import sessionmaker

from flyfun_common.db import current_user_id, get_db, DEV_USER_ID
from flyfun_common.db.models import UserPreferencesRow, UserRow
from weatherbrief.api.app import create_app
from weatherbrief.storage.flights import load_profile


@pytest.fixture
def app_db():
    from conftest import make_app_engine

    engine = make_app_engine()
    TestSession = sessionmaker(bind=engine)
    session = TestSession()
    session.add(UserRow(
        id=DEV_USER_ID, provider="local", provider_sub="dev",
        email="dev@localhost", display_name="Dev", approved=True,
    ))
    session.flush()
    session.add(UserPreferencesRow(user_id=DEV_USER_ID))
    session.commit()
    session.close()
    yield TestSession
    engine.dispose()


@pytest.fixture
def client(app_db, tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("ENVIRONMENT", "development")
    monkeypatch.setenv("JWT_SECRET", "test-secret")
    app = create_app()

    def _override_get_db():
        session = app_db()
        try:
            yield session
            session.commit()
        finally:
            session.close()

    app.dependency_overrides[get_db] = _override_get_db
    app.dependency_overrides[current_user_id] = lambda: DEV_USER_ID
    return TestClient(app, raise_server_exceptions=False)


def _create(client, settings: dict) -> int:
    r = client.post("/api/user/profiles", json={"name": "P", "settings": settings})
    assert r.status_code == 201, r.text
    return r.json()["id"]


def _put(client, pid: int, settings: dict):
    r = client.put(f"/api/user/profiles/{pid}", json={"settings": settings})
    assert r.status_code == 200, r.text
    return r


def _insert(app_db, settings: dict, template_key: str | None = None, name: str = "P") -> int:
    """A profile row written as is (no API pruning), as old profiles are stored."""
    from weatherbrief.db.models import FlightProfileRow

    session = app_db()
    try:
        row = FlightProfileRow(
            user_id=DEV_USER_ID, name=name, is_default=False,
            settings_json=json.dumps(settings), system_template_key=template_key,
        )
        session.add(row)
        session.commit()
        return row.id
    finally:
        session.close()


def _raw(app_db, pid: int) -> dict:
    """The *actual* stored settings dict (not the None-filled response model), so
    key ABSENCE is observable."""
    session = app_db()
    try:
        return load_profile(session, pid).settings
    finally:
        session.close()


def test_explicit_null_deletes_a_key(client, app_db):
    """A key sent as null is removed from the stored settings (follow the default)."""
    pid = _create(client, {"icing_method": "ogimet_dd", "cruise_altitude_ft": 6000})
    assert _raw(app_db, pid)["icing_method"] == "ogimet_dd"

    _put(client, pid, {"icing_method": None})
    stored = _raw(app_db, pid)
    assert "icing_method" not in stored          # deleted, not just nulled
    assert stored["cruise_altitude_ft"] == 6000  # sibling untouched


def test_omitted_key_is_untouched_partial_writer_safe(client, app_db):
    """A partial writer that omits keys never wipes unrelated ones."""
    pid = _create(client, {
        "icing_method": "ogimet_dd",
        "cloud_source": "dd",
        "cruise_altitude_ft": 6000,
    })
    # Partial PUT touching only the altitude — the audit's core safety property.
    _put(client, pid, {"cruise_altitude_ft": 7000})
    stored = _raw(app_db, pid)
    assert stored["cruise_altitude_ft"] == 7000
    assert stored["icing_method"] == "ogimet_dd"
    assert stored["cloud_source"] == "dd"


def test_resave_dense_profile_shrinks(client, app_db):
    """Re-saving with the pruned (sparse) payload shrinks an already-dense profile —
    the advisories block is replaced wholesale and the defaulted engine keys are
    deleted. Proves the server can *delete*, which a dict.update() merge cannot."""
    dense = {
        "icing_method": "ogimet_nwp",
        "cloud_source": "nwp",
        "convective_method": "nwp",
        "advisories": {
            "enabled": {"airport_wind": True},
            "params": {"airport_wind": {"crosswind_red_kt": 25}, "vmc_cruise": {"extent_pct_red": 50}},
        },
    }
    # Written straight to the table: since #1059 POST itself prunes, so only a
    # profile that predates it can still be dense.
    pid = _insert(app_db, dense)
    stored = _raw(app_db, pid)
    assert stored["icing_method"] == "ogimet_nwp"
    assert stored["advisories"]["params"] != {}

    # What the pruned client sends: engine keys at default → null; advisories block
    # complete but with its params emptied (all were at default).
    pruned = {
        "icing_method": None,
        "cloud_source": None,
        "convective_method": None,
        "advisories": {"enabled": {"airport_wind": True}, "params": {}},
    }
    _put(client, pid, pruned)

    stored = _raw(app_db, pid)
    assert "icing_method" not in stored
    assert "cloud_source" not in stored
    assert "convective_method" not in stored
    assert stored["advisories"].get("params", {}) == {}


def test_all_default_save_persists_no_engine_keys_or_params(client, app_db):
    """Saving a profile whose engine settings and params are all at default (the
    pruned client sends nulls / empty params) leaves settings_json with no engine
    keys and no advisories.params entries."""
    pid = _create(client, {"cruise_altitude_ft": 5500})
    _put(client, pid, {
        "icing_method": None,
        "cloud_source": None,
        "convective_method": None,
        "advisories": {"enabled": {"cloud_top": True}, "params": {}},
    })
    stored = _raw(app_db, pid)
    assert "icing_method" not in stored
    assert "cloud_source" not in stored
    assert "convective_method" not in stored
    assert stored["advisories"].get("params", {}) == {}


def test_response_reads_cloud_source_directly():
    """Post-#405 every profile is sparse and stores the bare ``cloud_source`` (the
    legacy fused ``cloud_method`` was swept off all profiles by ``alembic 079`` and
    its read-path fallback removed). The response model reads the stored source
    directly: present → reported; absent → ``None`` (client applies the declared
    default)."""
    from weatherbrief.api.profiles import ProfileSettings

    assert ProfileSettings(**{"cloud_source": "dd", "cruise_altitude_ft": 5500}).cloud_source == "dd"
    assert ProfileSettings(**{"cloud_source": "nwp"}).cloud_source == "nwp"
    # No engine key at all → None (client applies the declared default).
    assert ProfileSettings(**{"cruise_altitude_ft": 5000}).cloud_source is None


# --- #1059: live defaults, overrides only ------------------------------------


def test_response_carries_resolved_settings(client, app_db):
    pid = _insert(app_db, {"gramet_enabled": False}, template_key="vfr_only")
    body = client.get(f"/api/user/profiles/{pid}").json()
    assert body["overrides"]["flight_rules"] is None         # not stored
    assert body["overrides"]["gramet_enabled"] is False
    assert body["settings"]["flight_rules"] == "vfr_only"    # from the template
    assert body["settings"]["gramet_enabled"] is False       # stored override
    assert body["settings"]["flight_ceiling_ft"] == 10000
    assert body["settings"]["advisory_models"] is None


def test_saving_the_form_unchanged_does_not_grow_the_profile(client, app_db):
    """Acceptance: the web form sends every resolved value; nothing new is stored."""
    stored = {"cruise_altitude_ft": 6000, "advisories": {"enabled": {"cloud_top": True}}}
    pid = _insert(app_db, stored, template_key="vfr_only")
    resolved = client.get(f"/api/user/profiles/{pid}").json()["settings"]
    sent = {k: v for k, v in resolved.items() if k != "advisory_models"}
    sent["advisory_models"] = None  # toggle off
    _put(client, pid, sent)
    assert _raw(app_db, pid) == stored


def test_advisory_models_toggle(client, app_db):
    pid = _insert(app_db, {"models": ["gfs", "ecmwf", "icon", "ukmo"]})
    # On: stored even when equal to the briefing models.
    _put(client, pid, {"advisory_models": ["gfs", "ecmwf", "icon", "ukmo"]})
    assert _raw(app_db, pid)["advisory_models"] == ["gfs", "ecmwf", "icon", "ukmo"]
    # Off: null deletes it; advisories follow the briefing models.
    _put(client, pid, {"advisory_models": None})
    assert "advisory_models" not in _raw(app_db, pid)


def test_create_prunes_against_code_defaults(client, app_db):
    pid = _create(client, {"models": ["gfs", "ecmwf", "icon"], "gramet_enabled": True,
                           "cruise_altitude_ft": 6000})
    assert _raw(app_db, pid) == {"cruise_altitude_ft": 6000}


def test_seeded_profiles_store_only_the_enable_map(client, app_db):
    profiles = client.get("/api/user/profiles").json()
    seeded = [p for p in profiles if p["system_template_key"]]
    assert {p["system_template_key"] for p in seeded} == {"vfr_only", "ifr_conservative", "ifr_fiki"}
    for p in seeded:
        stored = _raw(app_db, p["id"])
        assert set(stored) <= {"advisories"} and set(stored.get("advisories", {})) <= {"enabled"}
    vfr = next(p for p in seeded if p["system_template_key"] == "vfr_only")
    assert vfr["settings"]["flight_rules"] == "vfr_only"


def test_reset_drops_every_override(client, app_db):
    pid = _insert(app_db, {"cruise_altitude_ft": 7000, "advisory_models": ["ecmwf"]},
                  template_key="ifr_fiki")
    r = client.post(f"/api/user/profiles/{pid}/reset")
    assert r.status_code == 200, r.text
    stored = _raw(app_db, pid)
    assert "cruise_altitude_ft" not in stored and "advisory_models" not in stored
    assert r.json()["settings"]["cruise_altitude_ft"] == 10000


def test_duplicate_grades_like_its_source(client, app_db):
    pid = _insert(app_db, {"advisories": {"enabled": {"cloud_top": True}}}, template_key="vfr_only")
    r = client.post(f"/api/user/profiles/{pid}/duplicate", json={"name": "Copy"})
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["system_template_key"] is None
    src = client.get(f"/api/user/profiles/{pid}").json()["settings"]
    assert body["settings"] == src
    assert _raw(app_db, body["id"])["flight_rules"] == "vfr_only"  # materialized


def test_system_templates_return_full_settings(client):
    tpls = client.get("/api/user/profiles/system-templates").json()
    fiki = next(t for t in tpls if t["key"] == "ifr_fiki")
    assert fiki["settings"]["models"]  # code default filled in
    assert fiki["settings"]["cruise_altitude_ft"] == 10000
    assert fiki["settings"]["advisory_models"] is None


def test_pipeline_context_is_resolved(app_db):
    from weatherbrief.api.profiles import load_profile_context

    pid = _insert(app_db, {}, template_key="vfr_only")
    session = app_db()
    try:
        ctx = load_profile_context(session, pid, DEV_USER_ID)
    finally:
        session.close()
    assert ctx.settings["flight_rules"] == "vfr_only"
    assert ctx.settings["gramet_enabled"] is True
    assert ctx.profile_id == pid and ctx.resolved.template_key == "vfr_only"


def test_migration_124_plan_and_apply(app_db):
    """The migration's plan on a table: seed subset converted, upcoming flight listed."""
    from datetime import datetime, timedelta, timezone

    from weatherbrief.db.models import FlightRow
    from weatherbrief.storage.profile_overrides_migration import (
        apply_profile_migration,
        plan_profile_migration,
    )

    seed = _insert(app_db, {"models": ["gfs", "ecmwf", "icon", "ukmo"],
                            "advisory_models": ["gfs", "ecmwf", "icon"],
                            "flight_rules": "vfr_ifr"}, template_key="ifr_conservative", name="A")
    custom = _insert(app_db, {"models": ["gfs", "ecmwf", "icon", "ukmo"],
                              "advisory_models": ["ukmo"]}, name="B")
    session = app_db()
    session.add(FlightRow(
        id="ZZ-TEST-1", user_id=DEV_USER_ID, profile_id=seed, route_name="ZZZZ-ZZZY",
        departure_time=datetime.now(timezone.utc) + timedelta(days=2),
    ))
    session.commit()
    conn = session.connection()
    report = plan_profile_migration(conn)
    by_id = {p.profile_id: p for p in report.plans}
    assert by_id[seed].advisory_models == "seed_subset"
    assert by_id[custom].advisory_models == "custom_subset"
    assert report.upcoming_flights == [("ZZ-TEST-1", seed)]
    assert any("seed_subset=1" in line for line in report.summary_lines())
    apply_profile_migration(conn, report)
    session.commit()
    session.close()
    # The template's aggregation / params never applied to this profile before
    # (no template layer), so they are pinned to the values it graded with.
    assert _raw(app_db, seed) == {
        "models": ["gfs", "ecmwf", "icon", "ukmo"],
        "advisories": {"aggregation": "majority",
                       "params": {"ifr_feasibility": {"min_arr_ceiling_ft": 400.0,
                                                      "min_dep_ceiling_ft": 200.0}}},
    }
    assert _raw(app_db, custom)["advisory_models"] == ["ukmo"]
