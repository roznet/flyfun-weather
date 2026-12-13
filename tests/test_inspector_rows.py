"""Point-inspector rows for the phones' full-screen cross-section (#963).

Unit tests for the row builder (wording parity with the web tooltip, order,
swatch scales, observed streams that did not report) and API tests for the
endpoint, the bundle key and the refresh-time sidecar.
"""

from __future__ import annotations

import gzip
import json
from pathlib import Path

import pytest

from weatherbrief.storage.inspector_rows import (
    SIDECAR_FILENAME,
    build_inspector_rows,
    fmt_fl,
    load_inspector_rows,
    model_rows,
    observed_rows,
    read_inspector_sidecar,
    surface_obscuration,
    terrain_at,
    write_inspector_sidecar,
)

# Reuse the compare-agreement API fixtures (same app + seeded pack shape).
from test_compare_agreement import _seed_pack, client_and_db  # noqa: F401


def _sounding(**kw):
    s = {"cloud_layers": [], "nwp_cloud_layers": None, "icing_zones": [],
         "icing_ogimet_nwp_zones": [], "sfip_zones": [], "inversion_layers": [],
         "vertical_motion": {"cat_risk_layers": []}, "convective": None,
         "convective_nwp": None, "indices": {}}
    s.update(kw)
    return s


def _manifest(soundings: list[dict], models=("ecmwf", "gfs")):
    return {
        "models": list(models),
        "analyses": [
            {"point_index": i, "distance_from_origin_nm": 10.0 * i, "waypoint_icao": "ZZAA" if i == 0 else None,
             "interpolated_time": "2026-12-05T10:00:00+00:00",
             "sounding": {m: s for m, s in p.items()}}
            for i, p in enumerate(soundings)
        ],
    }


# --- Wording -------------------------------------------------------------------

@pytest.mark.parametrize("ft,text", [(4000, "4,000 ft"), (5000, "FL050"), (12345, "FL123"), (850, "850 ft")])
def test_fmt_fl_matches_web(ft, text):
    assert fmt_fl(ft) == text


def test_icing_row_wording_and_swatch():
    rows = model_rows(_sounding(icing_zones=[{
        "base_ft": 5000, "top_ft": 8000, "risk": "moderate", "icing_type": "rime",
        "mean_icing_index": 61.6, "mean_temperature_c": -6.2, "sld_risk": True,
    }]), terrain_ft=0)
    [row] = rows
    assert row == {
        "layer": "icing-bands", "group": "Icing (Ogimet-DD)", "kind": "band",
        "base_ft": 5000.0, "top_ft": 8000.0,
        "text": "FL050–FL080 moderate rime (idx 62, T -6°C) +SLD",
        "swatch": {"scale": "icing", "value": "moderate"},
    }


def test_zero_risk_zones_are_left_out():
    rows = model_rows(_sounding(
        icing_zones=[{"base_ft": 5000, "top_ft": 8000, "risk": "none", "icing_type": "rime"}],
        vertical_motion={"cat_risk_layers": [{"base_ft": 20000, "top_ft": 22000, "risk": "none"}]},
    ), terrain_ft=0)
    assert rows == []


def test_rows_are_top_down_with_column_rows_last():
    rows = model_rows(_sounding(
        cloud_layers=[{"base_ft": 2000, "top_ft": 4000, "coverage": "BKN", "mean_dewpoint_depression_c": 0.8}],
        vertical_motion={"cat_risk_layers": [{"base_ft": 20000, "top_ft": 22000, "risk": "light",
                                              "richardson_number": 0.55}]},
        indices={"freezing_level_ft": 6000},
        convective_nwp={"risk_level": "high", "base_ft": None, "top_ft": None, "convective_precip_mm_h": 2.04},
    ), terrain_ft=900, sun={"elevation_deg": 20.2, "azimuth_deg": 181, "relative_bearing_deg": -40})
    assert [r["layer"] for r in rows] == [
        "cat-bands", "freezing-level", "cloud-bands", "terrain", "night-shading", "nwp-convective-bg",
    ]
    assert rows[0]["text"] == "FL200–FL220 CAT light (Ri 0.55)"
    assert rows[1]["kind"] == "line" and rows[1]["text"] == "0°C: 6,000 ft"
    assert rows[2]["swatch"] == {"scale": "cloud_dd", "value": 0.8, "coverage": "BKN"}
    assert rows[3]["text"] == "Terrain: 900 ft"
    assert rows[4]["text"] == "20° up · az 181°T · 40° left of track"
    assert rows[5]["kind"] == "column" and rows[5]["base_ft"] is None
    assert rows[5]["text"] == "NWP Conv: high\nTower: depth unresolved (cp 2.0 mm/h)"
    assert rows[5]["swatch"] == {"scale": "convective_wash", "value": "high"}


def test_thermo_convective_two_lines():
    rows = model_rows(_sounding(
        convective={"risk_level": "moderate", "base_ft": 3000, "top_ft": 25000, "cin_jkg": -5},
        indices={"cape_surface_jkg": 812.4, "cin_surface_jkg": -12.0,
                 "lcl_altitude_ft": 3000, "el_altitude_ft": 25000},
    ), terrain_ft=0)
    conv = next(r for r in rows if r["layer"] == "thermo-convective-bg")
    assert conv["text"] == "Thermo Conv: moderate (CAPE 812, CIN -12)\nLCL→EL: 3,000 ft–FL250"


def test_surface_obscuration_reads_nwp_layers_and_web_thresholds():
    s = _sounding(visibility_m=2500, temperature_2m_c=4.0, dewpoint_2m_c=3.5,
                  nwp_cloud_layers=[], cloud_layers=[{"base_ft": 600, "top_ft": 900, "coverage": "OVC",
                                                       "mean_dewpoint_depression_c": 5}])
    # NWP says clear sky ([]): the DD layer must not cap the band (web parity).
    z = surface_obscuration(s, s["nwp_cloud_layers"], 100)
    assert z["severity"] == "ifr" and z["top_ft"] == 1600 and z["reason"] == "visibility"
    row = next(r for r in model_rows(s, 100) if r["layer"] == "surface-obscuration-bands")
    assert row["text"].startswith("100 ft–1,600 ft IFR BR/MIFG (vis 2500 m, T/Td 4°C/4°C, RH 97%)")
    assert row["text"].endswith("[visibility]")


def test_no_sounding_still_gives_terrain():
    assert [r["layer"] for r in model_rows(None, 1200)] == ["terrain"]


def test_terrain_interpolation():
    prof = [{"distance_nm": 0, "elevation_ft": 100}, {"distance_nm": 10, "elevation_ft": 300},
            {"distance_nm": 20, "elevation_ft": None}]
    assert terrain_at(prof, 5) == 200
    assert terrain_at(prof, 30) == 300
    assert terrain_at([], 5) == 0
    assert terrain_at(prof, 10) == 300  # exactly on a sample
    # A void mid-profile is skipped (web interpolateTerrainElevation), not read as 0.
    gap = [{"distance_nm": 0, "elevation_ft": 100}, {"distance_nm": 10, "elevation_ft": None},
           {"distance_nm": 20, "elevation_ft": 300}]
    assert terrain_at(gap, 10) == 200


def test_build_payload_shape():
    payload = build_inspector_rows(_manifest([
        {"ecmwf": _sounding(), "gfs": _sounding(indices={"freezing_level_ft": 4000})},
        {"ecmwf": _sounding()},
    ]), {"points": [{"distance_nm": 0, "elevation_ft": 50}, {"distance_nm": 10, "elevation_ft": 50}]})
    assert payload["version"] == 1
    assert payload["points"][0] == {"point_index": 0, "distance_nm": 0.0,
                                    "time": "2026-12-05T10:00:00+00:00", "waypoint": "ZZAA", "terrain_ft": 50}
    assert len(payload["models"]["gfs"]) == 2
    assert [r["layer"] for r in payload["models"]["gfs"][0]] == ["freezing-level", "terrain"]
    assert [r["layer"] for r in payload["models"]["gfs"][1]] == ["terrain"]  # model missing at point 1


# --- Observed -----------------------------------------------------------------

def _observed(**streams):
    obs = {"radii_nm": [5, 10], "stations": [{"id": "s0", "enroute_distance_nm": 1.0}]}
    obs.update({k: {"stations": [{"station_id": "s0", "annuli": v}]} for k, v in streams.items()})
    return obs


def test_observed_only_speaks_for_reporting_streams():
    obs = _observed(reflectivity=[{"radius_nm": 10, "insufficient_coverage": False, "max_value": None}])
    [[row]] = observed_rows(obs, [0.0])
    # Lightning did not report: no "no flashes" manufactured from a default.
    assert row["text"] == "no echo"
    assert row["kind"] == "column"


def test_observed_lightning_and_tops_bins():
    obs = _observed(
        lightning=[{"radius_nm": 10, "flash_count": 3, "flashes_per_1000km2_per_min": 0.42}],
        cloud_tops=[{"radius_nm": 10, "insufficient_coverage": False, "highest_fl": 361, "valid_px": 200,
                     "detected_px": 100, "fl_fine": {"120": 8, "130": 0}, "coldest_top_k": 220.15,
                     "highest_cloudiness": 0.95, "quality_method": {"9": 20}}],
    )
    rows = observed_rows(obs, [0.0, 30.0])
    assert rows[1] == []  # beyond the match tolerance
    texts = [r["text"] for r in rows[0]]
    assert texts[0].startswith("FL120-130 · 4% of sky (8 px) · coldest -53°C · 95% opaque (solid)")
    assert texts[0].endswith("20% multi-layer suspect")
    assert "3 flashes (0.4/1000km²/min)" in texts
    assert any(t.startswith("highest top FL361") for t in texts)


def test_observed_absent_is_none():
    assert observed_rows(None, [0.0]) is None
    assert observed_rows({"radii_nm": []}, [0.0]) is None


# --- Sidecar ------------------------------------------------------------------

def test_sidecar_round_trip_and_fallback(tmp_path):
    ra = _manifest([{"ecmwf": _sounding(indices={"freezing_level_ft": 4000}), "gfs": _sounding()}])
    assert write_inspector_sidecar(tmp_path, ra, None) == 1
    assert read_inspector_sidecar(tmp_path) == build_inspector_rows(ra, None)
    # Corrupt / absent sidecar: rebuilt from route_analyses.json.
    (tmp_path / SIDECAR_FILENAME).write_bytes(b"not gzip")
    (tmp_path / "route_analyses.json").write_text(json.dumps(ra))
    assert load_inspector_rows(tmp_path)["models"] == build_inspector_rows(ra, None)["models"]
    # The rebuild is cached: the next request reads the sidecar, no temp file left.
    assert read_inspector_sidecar(tmp_path) == build_inspector_rows(ra, None)
    assert not list(tmp_path.glob("*.tmp"))
    assert load_inspector_rows(tmp_path / "missing") is None


def test_save_route_analyses_writes_inspector_sidecar(tmp_path):
    """The refresh path writes the sidecar next to route_analyses.json."""
    from datetime import datetime, timezone

    from weatherbrief.models import RouteAnalysesManifest
    from weatherbrief.tasks.artifacts import save_route_analyses

    manifest = RouteAnalysesManifest(
        route_name="zzaa_zzbb", target_date="2026-12-05",
        departure_time=datetime(2026, 12, 5, 9, tzinfo=timezone.utc), flight_duration_hours=1.0,
        total_distance_nm=10.0, cruise_altitude_ft=6000, models=["ecmwf"],
        analyses=[{"point_index": 0, "lat": 51.0, "lon": 0.0, "distance_from_origin_nm": 0.0,
                   "interpolated_time": datetime(2026, 12, 5, 9, tzinfo=timezone.utc),
                   "forecast_hour": datetime(2026, 12, 5, 9, tzinfo=timezone.utc), "track_deg": 90.0}],
    )
    save_route_analyses(tmp_path, manifest)
    payload = json.loads(gzip.decompress((tmp_path / SIDECAR_FILENAME).read_bytes()))
    assert payload["version"] == 1 and len(payload["points"]) == 1
    # A rewrite without sidecars (eval rerun) drops the now-stale one.
    save_route_analyses(tmp_path, manifest, sidecar=False)
    assert not (tmp_path / SIDECAR_FILENAME).exists()


# --- Endpoint + bundle -----------------------------------------------------------

def _write_pack(Session, suffix, with_observed=False):
    from flyfun_common.db import DEV_USER_ID
    from weatherbrief.storage.flights import pack_dir_for

    flight, ts = _seed_pack(Session, suffix)
    pack_dir = Path(pack_dir_for(DEV_USER_ID, flight.id, ts))
    pack_dir.mkdir(parents=True, exist_ok=True)
    (pack_dir / "route_analyses.json").write_text(json.dumps(_manifest([
        {"ecmwf": _sounding(icing_zones=[{"base_ft": 5000, "top_ft": 8000, "risk": "light",
                                          "icing_type": "rime"}]), "gfs": _sounding()},
    ])))
    if with_observed:
        obs = _observed(reflectivity=[{"radius_nm": 10, "insufficient_coverage": True, "max_value": None}])
        (pack_dir / "briefing.json").write_text(json.dumps({"observed_conditions": obs}))
    return flight, ts


def test_endpoint_serves_rows_and_observed(client_and_db):  # noqa: F811
    client, Session = client_and_db
    flight, ts = _write_pack(Session, "insp", with_observed=True)
    resp = client.get(f"/api/flights/{flight.id}/packs/{ts}/inspector-rows")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["models"]["ecmwf"][0][0]["text"] == "FL050–FL080 light rime"
    assert body["observed"][0][0]["text"] == "no radar coverage"


def test_endpoint_404_without_route_analyses(client_and_db):  # noqa: F811
    from flyfun_common.db import DEV_USER_ID
    from weatherbrief.storage.flights import pack_dir_for

    client, Session = client_and_db
    flight, ts = _seed_pack(Session, "insp-missing")
    Path(pack_dir_for(DEV_USER_ID, flight.id, ts)).mkdir(parents=True, exist_ok=True)
    assert client.get(f"/api/flights/{flight.id}/packs/{ts}/inspector-rows").status_code == 404


def test_bundle_carries_inspector_rows(client_and_db):  # noqa: F811
    client, Session = client_and_db
    flight, ts = _write_pack(Session, "insp-bundle", with_observed=True)
    bundled = client.get(f"/api/flights/{flight.id}/packs/{ts}/bundle").json()["inspector-rows"]
    online = client.get(f"/api/flights/{flight.id}/packs/{ts}/inspector-rows").json()
    assert bundled == online


def test_radar_profile_rows_three_states_and_tops():
    # One column at 2 NM: not seen to 1,000 ft, clear to 3,000, 40-46 dBZ echo
    # to 8,000, clear to 10,000, not seen above (#1093).
    profile = {
        "alt_step_ft": 500, "distances_nm": [0.0, 1.0, 2.0],
        "columns": [[[-128, 80]], [[-128, 80]], [[-128, 2], [-127, 4], [40, 6], [46, 4], [-127, 4], [-128, 60]]],
        "echo_top_ft": [None, None, 8000], "echo_top_capped": [False, False, False],
        "core_top_ft": [None, None, 8000], "core_top_capped": [False, False, False],
        "column_age_minutes": [None, None, 7.4],
    }
    obs = _observed()
    obs["radar_profile"] = profile
    rows = observed_rows(obs, [2.2, 9.0])
    assert rows[1] == []
    texts = [(r["kind"], r.get("base_ft"), r["text"]) for r in rows[0]]
    assert ("band", 10000.0, "not seen by radar") == texts[0]
    assert ("band", 3000.0, "echo, peak 46 dBZ") in texts
    assert ("band", 0.0, "not seen by radar") in texts
    assert texts[-1][2] == "echo top 8,000 ft · core top 8,000 ft · scan 7 min old"
    assert all(r["layer"] == "observed-radar" for r in rows[0])
