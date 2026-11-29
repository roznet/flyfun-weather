"""Model agreement for the cross-section compare view (#1043).

Unit tests for the interval builder (tiers, majority / worst, tolerance,
models without data) and one API test for the endpoint.
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from weatherbrief.analysis.compare_agreement import (
    TIER_ALL,
    TIER_MOST,
    TIER_SOME,
    build_compare_agreement,
    majority_value,
    tier_for,
)


def _icing(*zones):
    return [{"base_ft": b, "top_ft": t, "risk": r} for b, t, r in zones]


def _sounding(**kw):
    s = {"cloud_layers": [], "nwp_cloud_layers": [], "icing_zones": [],
         "icing_ogimet_nwp_zones": [], "sfip_zones": [], "inversion_layers": [],
         "vertical_motion": {"cat_risk_layers": []}, "convective": None,
         "convective_nwp": None, "indices": {}}
    s.update(kw)
    return s


def _manifest(points: list[dict[str, dict | None]], models=("ecmwf", "gfs", "icon")):
    return {
        "models": list(models),
        "analyses": [
            {"point_index": i, "distance_from_origin_nm": 10.0 * i,
             "sounding": {m: s for m, s in p.items() if s is not None}}
            for i, p in enumerate(points)
        ],
    }


def _intervals(payload, layer, point=0):
    return payload["bands"][layer][point]["intervals"]


# --- Rules -------------------------------------------------------------------

@pytest.mark.parametrize("agree,n,tier", [
    (3, 3, TIER_ALL), (2, 3, TIER_MOST), (1, 3, TIER_SOME),
    (2, 4, TIER_SOME), (3, 4, TIER_MOST), (1, 1, TIER_ALL), (0, 3, None),
])
def test_tier_thresholds(agree, n, tier):
    assert tier_for(agree, n) == tier


def test_majority_value_is_what_more_than_half_reach():
    # severe, light, moderate → sorted 3,2,1 → index 1 = moderate
    assert majority_value([3, 1, 2]) == 2
    # four models, two absent: index 2 = 0 (no majority)
    assert majority_value([3, 2, 0, 0]) == 0
    assert majority_value([]) == 0


# --- Icing --------------------------------------------------------------------

def test_icing_all_agree_majority_and_worst():
    m = _manifest([{
        "ecmwf": _sounding(icing_zones=_icing((4000, 6000, "severe"))),
        "gfs": _sounding(icing_zones=_icing((4000, 6000, "light"))),
        "icon": _sounding(icing_zones=_icing((4000, 6000, "moderate"))),
    }])
    [iv] = _intervals(build_compare_agreement(m), "icing-bands")
    assert iv["tier"] == TIER_ALL and iv["agree"] == 3 and iv["with_data"] == 3
    assert iv["severity"] == "moderate" and iv["worst"] == "severe"
    assert iv["by_model"] == {"ecmwf": "severe", "gfs": "light", "icon": "moderate"}
    assert iv["worse_outline"] is True


def test_icing_partial_overlap_splits_into_tiers():
    m = _manifest([{
        "ecmwf": _sounding(icing_zones=_icing((3000, 7000, "moderate"))),
        "gfs": _sounding(icing_zones=_icing((5000, 7000, "moderate"))),
        "icon": _sounding(icing_zones=_icing((6000, 9000, "light"))),
    }])
    ivs = _intervals(build_compare_agreement(m), "icing-bands")
    spans = [(iv["base_ft"], iv["top_ft"], iv["tier"]) for iv in ivs]
    assert spans == [
        (3000, 5000, TIER_SOME),
        (5000, 6000, TIER_MOST),
        (6000, 7000, TIER_ALL),
        (7000, 9000, TIER_SOME),
    ]
    # One-model area: coloured by that model, not by the (empty) majority.
    assert ivs[0]["severity"] == "moderate"
    assert ivs[3]["severity"] == "light"
    # All three, majority moderate, worst moderate: no outline.
    assert ivs[2]["severity"] == "moderate" and ivs[2]["worse_outline"] is False


def test_light_worst_never_outlined():
    m = _manifest([{
        "ecmwf": _sounding(icing_zones=_icing((4000, 6000, "light"))),
        "gfs": _sounding(), "icon": _sounding(),
    }])
    [iv] = _intervals(build_compare_agreement(m), "icing-bands")
    assert iv["tier"] == TIER_SOME and iv["worse_outline"] is False


def test_models_without_data_excluded_from_count():
    """AROME out of domain (no sounding) must not read as disagreement."""
    m = _manifest([{
        "ecmwf": _sounding(icing_zones=_icing((4000, 6000, "moderate"))),
        "gfs": _sounding(icing_zones=_icing((4000, 6000, "moderate"))),
        "arome": None,
    }], models=("ecmwf", "gfs", "arome"))
    payload = build_compare_agreement(m)
    point = payload["bands"]["icing-bands"][0]
    assert point["with_data"] == 2 and point["no_data"] == ["arome"]
    [iv] = point["intervals"]
    assert iv["tier"] == TIER_ALL and "arome" not in iv["by_model"]


def test_ogimet_nwp_without_native_clouds_is_no_data():
    m = _manifest([{
        "ecmwf": _sounding(icing_ogimet_nwp_zones=_icing((4000, 6000, "light"))),
        "gfs": _sounding(nwp_cloud_layers=None),
    }], models=("ecmwf", "gfs"))
    point = build_compare_agreement(m)["bands"]["icing-ogimet-nwp-bands"][0]
    assert point["no_data"] == ["gfs"]
    assert point["intervals"][0]["tier"] == TIER_ALL


def test_model_selection_restricts_and_drops_unknown():
    m = _manifest([{
        "ecmwf": _sounding(icing_zones=_icing((4000, 6000, "moderate"))),
        "gfs": _sounding(),
        "icon": _sounding(),
    }])
    payload = build_compare_agreement(m, ["ecmwf", "nope"])
    assert payload["models"] == ["ecmwf"]
    [iv] = _intervals(payload, "icing-bands")
    assert iv["tier"] == TIER_ALL and iv["with_data"] == 1


def test_only_unknown_models_gives_empty_answer():
    m = _manifest([{"ecmwf": _sounding(icing_zones=_icing((4000, 6000, "moderate")))}],
                  models=("ecmwf",))
    payload = build_compare_agreement(m, ["nope"])
    assert payload["models"] == []
    assert payload["bands"]["icing-bands"][0]["intervals"] == []


def test_repeated_model_counts_once():
    m = _manifest([{
        "ecmwf": _sounding(icing_zones=_icing((4000, 6000, "moderate"))),
        "gfs": _sounding(),
    }], models=("ecmwf", "gfs"))
    payload = build_compare_agreement(m, ["gfs", "ecmwf", "gfs"])
    assert payload["models"] == ["gfs", "ecmwf"]
    [iv] = _intervals(payload, "icing-bands")
    assert iv["with_data"] == 2 and iv["tier"] == TIER_SOME


def test_malformed_zone_is_skipped_not_fatal():
    m = _manifest([{
        "ecmwf": _sounding(icing_zones=[{"top_ft": 6000, "risk": "severe"},
                                        {"base_ft": None, "top_ft": 5000, "risk": "light"},
                                        {"base_ft": 4000, "top_ft": 6000, "risk": "moderate"}],
                           cloud_layers=[{"base_ft": 1000}]),
    }], models=("ecmwf",))
    payload = build_compare_agreement(m)
    [iv] = _intervals(payload, "icing-bands")
    assert iv["severity"] == "moderate"
    assert _intervals(payload, "square-cloud-bands") == []


# --- Turbulence tolerance -----------------------------------------------------

def _cat(*zones):
    return {"cat_risk_layers": [{"base_ft": b, "top_ft": t, "risk": r} for b, t, r in zones]}


def test_cat_layers_within_tolerance_agree():
    m = _manifest([{
        "ecmwf": _sounding(vertical_motion=_cat((20000, 20500, "moderate"))),
        "gfs": _sounding(vertical_motion=_cat((21000, 21400, "light"))),
        "icon": _sounding(),
    }])
    ivs = _intervals(build_compare_agreement(m), "cat-bands")
    # Two drawn intervals (the gap nobody has is not drawn), each agreed by 2.
    assert [(iv["base_ft"], iv["top_ft"]) for iv in ivs] == [(20000, 20500), (21000, 21400)]
    assert all(iv["agree"] == 2 and iv["tier"] == TIER_MOST for iv in ivs)


def test_cat_layers_beyond_tolerance_do_not_agree():
    m = _manifest([{
        "ecmwf": _sounding(vertical_motion=_cat((20000, 20500, "moderate"))),
        "gfs": _sounding(vertical_motion=_cat((22000, 22400, "light"))),
    }], models=("ecmwf", "gfs"))
    ivs = _intervals(build_compare_agreement(m), "cat-bands")
    assert all(iv["agree"] == 1 and iv["tier"] == TIER_SOME for iv in ivs)


def test_icing_has_no_tolerance():
    m = _manifest([{
        "ecmwf": _sounding(icing_zones=_icing((4000, 5000, "light"))),
        "gfs": _sounding(icing_zones=_icing((5500, 6000, "light"))),
    }], models=("ecmwf", "gfs"))
    ivs = _intervals(build_compare_agreement(m), "icing-bands")
    assert all(iv["agree"] == 1 for iv in ivs)


# --- Clouds -------------------------------------------------------------------

def test_cloud_cover_majority_and_worst():
    def nwp(pct):
        return [{"base_ft": 2000, "top_ft": 4000, "coverage": "bkn", "mean_cloud_cover_pct": pct}]
    m = _manifest([{
        "ecmwf": _sounding(nwp_cloud_layers=nwp(90)),
        "gfs": _sounding(nwp_cloud_layers=nwp(40)),
        "icon": _sounding(nwp_cloud_layers=nwp(70)),
    }])
    [iv] = _intervals(build_compare_agreement(m), "square-nwp-cloud-bands")
    assert iv["severity"] == 70 and iv["worst"] == 90 and iv["tier"] == TIER_ALL
    assert "worse_outline" not in iv


def test_dd_cloud_falls_back_to_coverage_class():
    m = _manifest([{
        "ecmwf": _sounding(cloud_layers=[{"base_ft": 1000, "top_ft": 3000, "coverage": "ovc"}]),
    }], models=("ecmwf",))
    [iv] = _intervals(build_compare_agreement(m), "square-cloud-bands")
    assert iv["severity"] == 90


# --- Convection ---------------------------------------------------------------

def test_convection_per_model_risk_and_most_fire():
    def conv(risk):
        return {"risk_level": risk, "base_ft": 3000, "top_ft": 25000}
    m = _manifest([{
        "ecmwf": _sounding(convective=conv("high")),
        "gfs": _sounding(convective=conv("moderate")),
        "icon": _sounding(convective=conv("marginal")),
    }])
    point = build_compare_agreement(m)["bands"]["thermo-convective-bg"][0]
    assert point["by_model"] == {"ecmwf": "high", "gfs": "moderate", "icon": "none"}
    assert point["firing"] == 2 and point["most_fire"] is True
    assert point["majority_risk"] == "moderate"
    [iv] = point["intervals"]
    assert iv["tier"] == TIER_MOST and iv["severity"] == "moderate"


def test_nwp_convection_absent_block_is_no_data():
    m = _manifest([{
        "ecmwf": _sounding(convective_nwp={"risk_level": "low", "base_ft": 3000, "top_ft": 9000}),
        "gfs": _sounding(convective_nwp=None),
    }], models=("ecmwf", "gfs"))
    point = build_compare_agreement(m)["bands"]["nwp-convective-bg"][0]
    assert point["no_data"] == ["gfs"] and point["most_fire"] is True


# --- Lines ----------------------------------------------------------------------

def test_line_envelope():
    m = _manifest([{
        "ecmwf": _sounding(indices={"freezing_level_ft": 5000}),
        "gfs": _sounding(indices={"freezing_level_ft": 7000}),
        "icon": _sounding(indices={}),
    }])
    line = build_compare_agreement(m)["lines"]["freezing-level"][0]
    assert line == {"point_index": 0, "distance_nm": 0.0, "with_data": 2,
                    "min_ft": 5000.0, "max_ft": 7000.0, "mean_ft": 6000.0}


# --- Endpoint -------------------------------------------------------------------

@pytest.fixture
def client_and_db(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from sqlalchemy.orm import sessionmaker

    from conftest import make_app_engine
    from flyfun_common.db import DEV_USER_ID, current_user_id, get_db
    from flyfun_common.db.models import UserPreferencesRow, UserRow
    from weatherbrief.api.app import create_app

    engine = make_app_engine()
    Session = sessionmaker(bind=engine)
    s = Session()
    s.add(UserRow(id=DEV_USER_ID, provider="local", provider_sub="dev",
                  email="dev@localhost", display_name="Dev", approved=True))
    s.flush()
    s.add(UserPreferencesRow(user_id=DEV_USER_ID))
    s.commit()
    s.close()

    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("ENVIRONMENT", "production")
    monkeypatch.setenv("JWT_SECRET", "test-secret")
    app = create_app()

    def _db():
        session = Session()
        try:
            yield session
            session.commit()
        finally:
            session.close()

    app.dependency_overrides[get_db] = _db
    app.dependency_overrides[current_user_id] = lambda: DEV_USER_ID
    yield TestClient(app, raise_server_exceptions=False), Session
    engine.dispose()


def _seed_pack(Session, suffix: str):
    from flyfun_common.db import DEV_USER_ID
    from weatherbrief.models import BriefingPackMeta, Flight
    from weatherbrief.storage.flights import save_flight, save_pack_meta

    now = datetime.now(timezone.utc)
    flight = Flight(
        id="zzaa_zzbb-" + hashlib.sha256(suffix.encode()).hexdigest()[:6],
        user_id=DEV_USER_ID, route_name="zzaa_zzbb", waypoints=["EGTK", "LSGS"],
        departure_time=now + timedelta(days=2), cruise_altitude_ft=8000,
        flight_ceiling_ft=18000, flight_duration_hours=2.0,
        created_at=now - timedelta(days=1),
    )
    session = Session()
    save_flight(session, flight, DEV_USER_ID)
    meta = BriefingPackMeta(
        flight_id=flight.id, fetch_timestamp=now - timedelta(hours=1), days_out=2,
        has_gramet=False, has_skewt=False, has_digest=False,
    )
    save_pack_meta(session, meta)
    session.commit()
    session.close()
    return flight, meta.fetch_timestamp.isoformat()


def test_endpoint_returns_agreement_for_selected_models(client_and_db):
    from flyfun_common.db import DEV_USER_ID
    from weatherbrief.storage.flights import pack_dir_for

    client, Session = client_and_db
    flight, ts = _seed_pack(Session, "ok")
    pack_dir = Path(pack_dir_for(DEV_USER_ID, flight.id, ts))
    pack_dir.mkdir(parents=True, exist_ok=True)
    (pack_dir / "route_analyses.json").write_text(json.dumps(_manifest([{
        "ecmwf": _sounding(icing_zones=_icing((4000, 6000, "moderate"))),
        "gfs": _sounding(icing_zones=_icing((4000, 6000, "light"))),
        "icon": _sounding(),
    }])))

    resp = client.get(f"/api/flights/{flight.id}/packs/{ts}/compare-agreement",
                      params={"models": "ecmwf,gfs"})
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["models"] == ["ecmwf", "gfs"]
    [iv] = body["bands"]["icing-bands"][0]["intervals"]
    assert iv["tier"] == "all" and iv["severity"] == "light" and iv["worst"] == "moderate"

    resp = client.get(f"/api/flights/{flight.id}/packs/{ts}/compare-agreement")
    assert resp.json()["models"] == ["ecmwf", "gfs", "icon"]


def test_endpoint_404_without_route_analyses(client_and_db):
    from flyfun_common.db import DEV_USER_ID
    from weatherbrief.storage.flights import pack_dir_for

    client, Session = client_and_db
    flight, ts = _seed_pack(Session, "missing")
    Path(pack_dir_for(DEV_USER_ID, flight.id, ts)).mkdir(parents=True, exist_ok=True)
    resp = client.get(f"/api/flights/{flight.id}/packs/{ts}/compare-agreement")
    assert resp.status_code == 404


# --- Offline bundle (#1046) ------------------------------------------------------

def test_bundle_carries_agreement_for_default_model_set(client_and_db):
    """/bundle's compare-agreement equals the endpoint's all-models answer.

    The phones request ``models=[]`` (cache key ``compare-agreement``) when no
    model chip is unticked, so this bundled entry is what they draw offline.
    The explicit full list gives the same answer, so online and offline agree.
    """
    from flyfun_common.db import DEV_USER_ID
    from weatherbrief.storage.flights import pack_dir_for

    client, Session = client_and_db
    flight, ts = _seed_pack(Session, "bundle")
    pack_dir = Path(pack_dir_for(DEV_USER_ID, flight.id, ts))
    pack_dir.mkdir(parents=True, exist_ok=True)
    (pack_dir / "route_analyses.json").write_text(json.dumps(_manifest([{
        "ecmwf": _sounding(icing_zones=_icing((4000, 6000, "moderate"))),
        "gfs": _sounding(icing_zones=_icing((4000, 6000, "light"))),
        "icon": _sounding(),
    }])))

    resp = client.get(f"/api/flights/{flight.id}/packs/{ts}/bundle")
    assert resp.status_code == 200, resp.text
    bundled = resp.json()["compare-agreement"]

    default = client.get(f"/api/flights/{flight.id}/packs/{ts}/compare-agreement").json()
    explicit = client.get(f"/api/flights/{flight.id}/packs/{ts}/compare-agreement",
                          params={"models": "ecmwf,gfs,icon"}).json()
    assert bundled == default == explicit
    assert bundled["models"] == ["ecmwf", "gfs", "icon"]


def test_bundle_without_route_analyses_has_no_agreement(client_and_db):
    """An old or partial pack: the key is absent, which clients read as an old bundle."""
    from flyfun_common.db import DEV_USER_ID
    from weatherbrief.storage.flights import pack_dir_for

    client, Session = client_and_db
    flight, ts = _seed_pack(Session, "bundle-empty")
    Path(pack_dir_for(DEV_USER_ID, flight.id, ts)).mkdir(parents=True, exist_ok=True)
    resp = client.get(f"/api/flights/{flight.id}/packs/{ts}/bundle")
    assert resp.status_code == 200, resp.text
    assert "compare-agreement" not in resp.json()
