"""Tests for weather-based alternate airports (issue #210).

Covers:
- geometry: before/after classification + the detour pair
- candidate filters: instrument-approach gate, runway suitability; major/scheduled
  fields are returned and flagged (is_major), not excluded
- consistency: the shared assembly yields the same category/crosswind as the
  forecast map's ``map_queries`` wrappers for a fixed snapshot ("Seam 2").
"""

from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from weatherbrief.models.analysis import RouteConfig, Waypoint
from weatherbrief.tasks import alternates as alt_mod
from weatherbrief.tasks.alternates import run_alternates

NOW = datetime(2026, 6, 5, 6, 0, 0, tzinfo=timezone.utc)
DEPARTURE = datetime(2026, 6, 6, 8, 0, 0, tzinfo=timezone.utc)  # D-1 → stage gate ok


# ---------------------------------------------------------------------------
# Fake euro_aip model
# ---------------------------------------------------------------------------


class _FakeApproaches:
    def __init__(self, exists: bool, best_type: str | None):
        self._exists = exists
        self._best_type = best_type

    def exists(self) -> bool:
        return self._exists

    def most_precise(self):
        if not self._exists:
            return None
        return SimpleNamespace(approach_type=self._best_type)


class _FakeProceduresQuery:
    def __init__(self, exists: bool, best_type: str | None):
        self._approaches = _FakeApproaches(exists, best_type)

    def approaches(self):
        return self._approaches


class _FakeAirport:
    def __init__(
        self, ident, lat, lon, *,
        type="small_airport", scheduled_service="no",
        has_hard_runway=True, longest_runway_length_ft=4000,
        point_of_entry=False, has_approach=True, best_approach="ILS", name=None,
        iso_country=None,
    ):
        self.ident = ident
        self.latitude_deg = lat
        self.longitude_deg = lon
        self.type = type
        self.scheduled_service = scheduled_service
        self.has_hard_runway = has_hard_runway
        self.longest_runway_length_ft = longest_runway_length_ft
        self.point_of_entry = point_of_entry
        self.iso_country = iso_country
        self.name = name or ident
        self._pq = _FakeProceduresQuery(has_approach, best_approach)

    @property
    def procedures_query(self):
        return self._pq


class _FakeAirportCollection:
    def __init__(self, airports):
        self._airports = airports

    def all(self):
        return self._airports

    def get(self, icao):
        return next((a for a in self._airports if a.ident == icao), None)


class _FakeModel:
    def __init__(self, near_results, all_airports=None):
        self._near = near_results
        self.airports = _FakeAirportCollection(all_airports or [])

    def find_airports_near_route(self, route_icaos, distance_nm=50.0):
        return self._near

    def get_airport(self, icao):
        return self.airports.get(icao)


def _route():
    return RouteConfig(
        name="EGKK-EGPF",
        waypoints=[
            Waypoint(icao="EGKK", name="Gatwick", lat=51.15, lon=-0.18),
            Waypoint(icao="EGPF", name="Glasgow", lat=55.87, lon=-4.43),
        ],
        flight_duration_hours=2.0,
    )


def _snap(icao, model, *, ceiling=5000.0, vis_m=9999.0, ws=8.0, wd=270.0):
    """A column-keyed snapshot dict (keys == AirportForecastSnapshotRow columns)."""
    return {
        "icao": icao,
        "model": model,
        "model_init_time": NOW,
        "forecast_hour": NOW,
        "sounding_ceiling_ft": ceiling,
        "nwp_ceiling_ft": None,
        "cloud_base_ft": None,
        "lcl_ft": None,
        "visibility_m": vis_m,
        "wind_speed_10m_kt": ws,
        "wind_direction_10m_deg": wd,
        "wind_gusts_10m_kt": None,
        "cloud_cover_pct": 20.0,
        "cape_jkg": 10.0,
        "sounding_convective_risk": "none",
        "temperature_2m_c": 14.0,
    }


def _all_models(icao, **kw):
    return {m: _snap(icao, m, **kw) for m in ("gfs", "icon", "ecmwf")}


def _run(route, near_results, snapshots_by_icao, *, all_airports=None, runways=None):
    """Drive run_alternates with euro_aip + fetch fully mocked."""
    model = _FakeModel(near_results, all_airports=all_airports)
    with patch("weatherbrief.airports._load_airport_model", return_value=model), \
         patch("weatherbrief.airports.get_runway_ends", return_value=runways or {}), \
         patch.object(alt_mod, "_fetch_eta_snapshots", return_value=snapshots_by_icao):
        return run_alternates(
            route=route,
            target_time=DEPARTURE,
            airports_db_path="/fake/nav.db",
            now=NOW,
        )


# ---------------------------------------------------------------------------
# Geometry: before / after + detour pair
# ---------------------------------------------------------------------------


def test_before_after_and_detour_pair():
    route = _route()
    # A "before" field near the departure, an "after" field near the destination.
    before = _FakeAirport("EGTC", 51.50, -0.50)
    after = _FakeAirport("EGPN", 55.50, -3.40)
    near = [
        {"airport": before, "enroute_distance_nm": 30.0, "segment_distance_nm": 8.0},
        {"airport": after, "enroute_distance_nm": None, "segment_distance_nm": 12.0},
    ]
    snaps = {
        "EGPF": _all_models("EGPF"),
        "EGTC": _all_models("EGTC"),
        "EGPN": _all_models("EGPN"),
    }
    result = _run(route, near, snaps)
    assert result is not None
    by_icao = {a.icao: a for a in result.alternates}

    assert by_icao["EGTC"].position == "before"
    assert by_icao["EGPN"].position == "after"

    # The whole point of the detour pair: a "before" field is cheap to divert to
    # early but expensive late (you'd backtrack from the destination).
    egtc = by_icao["EGTC"]
    assert egtc.detour_early_nm < egtc.detour_late_nm

    # Closest-first ranking.
    dists = [a.distance_from_dest_nm for a in result.alternates]
    assert dists == sorted(dists)


# ---------------------------------------------------------------------------
# Per-candidate instrument-approach gate
# ---------------------------------------------------------------------------


def test_per_candidate_approach_gate():
    # The gate is per-candidate, by the candidate's OWN weather (not the
    # destination's): a sub-VFR field with no approach is dropped; a VFR field
    # with no approach is kept (visual divert); a sub-VFR field WITH an approach
    # is kept.
    route = _route()
    ifr_iap = _FakeAirport("EGAA", 54.66, -6.22, has_approach=True, best_approach="ILS")
    ifr_no_iap = _FakeAirport("EGAE", 55.04, -7.16, has_approach=False, best_approach=None)
    vfr_no_iap = _FakeAirport("EGAC", 54.62, -5.87, has_approach=False, best_approach=None)
    near = [
        {"airport": ifr_iap, "enroute_distance_nm": 120.0, "segment_distance_nm": 10.0},
        {"airport": ifr_no_iap, "enroute_distance_nm": 130.0, "segment_distance_nm": 15.0},
        {"airport": vfr_no_iap, "enroute_distance_nm": 125.0, "segment_distance_nm": 12.0},
    ]
    snaps = {
        "EGPF": _all_models("EGPF", ceiling=600.0),   # destination IFR (irrelevant to the gate)
        "EGAA": _all_models("EGAA", ceiling=600.0),   # IFR + approach  → kept
        "EGAE": _all_models("EGAE", ceiling=600.0),   # IFR + no approach → dropped
        "EGAC": _all_models("EGAC", ceiling=5000.0),  # VFR + no approach → kept (visual divert)
    }
    result = _run(route, near, snaps)
    assert result is not None
    assert result.approach_filter_relaxed is False
    icaos = {a.icao for a in result.alternates}
    assert icaos == {"EGAA", "EGAC"}  # IFR-no-approach dropped; VFR-no-approach kept


def test_approach_gate_independent_of_destination_vfr():
    # Even when the destination is VFR, a sub-VFR candidate with no approach is
    # still unusable in its own conditions → dropped. A VFR candidate is kept.
    # (An approach-bearing candidate is present so procedure data exists and the
    # relaxation safety net does not trigger.)
    route = _route()
    ifr_iap = _FakeAirport("EGAA", 54.66, -6.22, has_approach=True, best_approach="ILS")
    ifr_no_iap = _FakeAirport("EGAE", 55.04, -7.16, has_approach=False, best_approach=None)
    vfr_no_iap = _FakeAirport("EGAC", 54.62, -5.87, has_approach=False, best_approach=None)
    near = [
        {"airport": ifr_iap, "enroute_distance_nm": 120.0, "segment_distance_nm": 10.0},
        {"airport": ifr_no_iap, "enroute_distance_nm": 130.0, "segment_distance_nm": 15.0},
        {"airport": vfr_no_iap, "enroute_distance_nm": 125.0, "segment_distance_nm": 12.0},
    ]
    snaps = {
        "EGPF": _all_models("EGPF", ceiling=5000.0),  # destination VFR
        "EGAA": _all_models("EGAA", ceiling=600.0),   # IFR + approach → kept
        "EGAE": _all_models("EGAE", ceiling=600.0),   # IFR + no approach → dropped
        "EGAC": _all_models("EGAC", ceiling=5000.0),  # VFR + no approach → kept
    }
    result = _run(route, near, snaps)
    assert result is not None
    assert result.require_approach is False  # informational: destination is VFR
    assert result.approach_filter_relaxed is False
    assert {a.icao for a in result.alternates} == {"EGAA", "EGAC"}


def test_approach_gate_relaxed_when_no_procedure_data():
    # Sub-VFR candidates lack an approach AND no candidate has any approach data
    # (procedure data absent from the airport DB) → don't go dark; keep them flagged.
    route = _route()
    a = _FakeAirport("EGKE", 51.10, -0.20, has_approach=False, best_approach=None)
    b = _FakeAirport("EGKH", 51.05, -0.30, has_approach=False, best_approach=None)
    near = [
        {"airport": a, "enroute_distance_nm": 200.0, "segment_distance_nm": 8.0},
        {"airport": b, "enroute_distance_nm": 205.0, "segment_distance_nm": 9.0},
    ]
    snaps = {
        "EGPF": _all_models("EGPF", ceiling=600.0),
        "EGKE": _all_models("EGKE", ceiling=600.0),  # IFR + no approach
        "EGKH": _all_models("EGKH", ceiling=600.0),  # IFR + no approach
    }
    result = _run(route, near, snaps)
    assert result is not None
    assert result.approach_filter_relaxed is True
    # Both shown (flagged), not dropped — missing reference data, not a real gate.
    assert {a.icao for a in result.alternates} == {"EGKE", "EGKH"}


# ---------------------------------------------------------------------------
# GA-appropriateness filters
# ---------------------------------------------------------------------------


def test_major_and_scheduled_returned_and_flagged():
    """large_airport / scheduled_service are no longer dropped — they are
    returned and flagged so the UI can hide them by default. Only is_major
    (== large_airport) marks a candidate; scheduled-service regional fields
    (e.g. EGTE Exeter) stay non-major and visible (the #-regression)."""
    route = _route()
    ok = _FakeAirport("EGPN", 55.50, -3.40)
    large = _FakeAirport("EGPK", 55.51, -4.59, type="large_airport")
    scheduled = _FakeAirport("EGPH", 55.95, -3.37, scheduled_service="yes")
    near = [
        {"airport": ok, "enroute_distance_nm": 200.0, "segment_distance_nm": 5.0},
        {"airport": large, "enroute_distance_nm": 205.0, "segment_distance_nm": 6.0},
        {"airport": scheduled, "enroute_distance_nm": 210.0, "segment_distance_nm": 7.0},
    ]
    snaps = {
        "EGPF": _all_models("EGPF"),
        "EGPN": _all_models("EGPN"),
        "EGPK": _all_models("EGPK"),
        "EGPH": _all_models("EGPH"),
    }
    result = _run(route, near, snaps)
    assert result is not None
    # All three now survive (each has a hard runway, length and an approach).
    by_icao = {a.icao: a for a in result.alternates}
    assert set(by_icao) == {"EGPN", "EGPK", "EGPH"}
    # Only the large_airport is flagged major.
    assert by_icao["EGPK"].is_major is True
    # A scheduled-service regional field is NOT major and stays visible.
    assert by_icao["EGPH"].is_major is False
    assert by_icao["EGPN"].is_major is False


def test_short_runway_excluded():
    route = _route()
    short = _FakeAirport("EGPN", 55.50, -3.40, longest_runway_length_ft=1200)
    ok = _FakeAirport("EGPT", 55.40, -3.50, longest_runway_length_ft=4000)
    near = [
        {"airport": short, "enroute_distance_nm": 200.0, "segment_distance_nm": 5.0},
        {"airport": ok, "enroute_distance_nm": 195.0, "segment_distance_nm": 5.0},
    ]
    snaps = {
        "EGPF": _all_models("EGPF"),
        "EGPN": _all_models("EGPN"),
        "EGPT": _all_models("EGPT"),
    }
    result = _run(route, near, snaps)
    assert result is not None
    assert {a.icao for a in result.alternates} == {"EGPT"}


# ---------------------------------------------------------------------------
# Nearest-improving picks
# ---------------------------------------------------------------------------


def test_nearest_improving_category_pick():
    route = _route()
    # Destination IFR; a nearer VFR field and a farther VFR field.
    near_vfr = _FakeAirport("EGPN", 55.60, -3.80)
    far_vfr = _FakeAirport("EGAA", 54.66, -6.22)
    near = [
        {"airport": near_vfr, "enroute_distance_nm": 220.0, "segment_distance_nm": 5.0},
        {"airport": far_vfr, "enroute_distance_nm": 150.0, "segment_distance_nm": 10.0},
    ]
    snaps = {
        "EGPF": _all_models("EGPF", ceiling=600.0),  # IFR
        "EGPN": _all_models("EGPN", ceiling=5000.0),  # VFR
        "EGAA": _all_models("EGAA", ceiling=5000.0),  # VFR
    }
    result = _run(route, near, snaps)
    assert result is not None
    picks = {p.axis: p for p in result.nearest_improving}
    cat_pick = picks["category"]
    # The geographically nearer VFR field wins the category axis.
    assert cat_pick.icao == "EGPN"
    egpn = next(a for a in result.alternates if a.icao == "EGPN")
    assert egpn.better_category is True


# ---------------------------------------------------------------------------
# Consistency: shared assembly == map_queries wrappers (Seam 2)
# ---------------------------------------------------------------------------


def test_shared_assembly_matches_map_queries():
    from weatherbrief.analysis import airport_consensus as ac
    from weatherbrief.models.airport_conditions import RunwayEnd
    from weatherbrief.tasks import map_queries as mq

    snap_dict = _snap("EGPF", "gfs", ceiling=800.0, vis_m=5000.0, ws=18.0, wd=240.0)
    row = SimpleNamespace(**snap_dict)

    # snap_to_dict: same lightweight per-model dict from a dict and from a row.
    shared = ac.snap_to_dict(snap_dict)
    via_row = mq._snap_to_dict(row)
    assert shared == via_row

    # enrich_wind: identical crosswind/headwind on the best runway.
    runways = [RunwayEnd(id="05", heading_deg=50.0), RunwayEnd(id="23", heading_deg=230.0)]
    d_shared = dict(shared)
    d_row = dict(via_row)
    ac.enrich_wind(d_shared, runways)
    mq._enrich_wind(d_row, runways)
    assert d_shared == d_row
    assert d_shared["crosswind_kt"] == pytest.approx(d_row["crosswind_kt"])

    # consensus: the shared function and the map_queries wrapper reduce the
    # same per-model data identically, under either aggregation mode.
    per_model = {"gfs": d_shared, "icon": dict(d_shared)}
    assert ac.consensus(per_model, mode="worst") == mq._consensus(per_model, mode="worst")
    assert ac.consensus(per_model, mode="majority") == mq._consensus(per_model, mode="majority")


# ---------------------------------------------------------------------------
# Stage timing optimisation (issue #271): concurrent model passes + decode
# priority inheritance.
# ---------------------------------------------------------------------------


def _meta(epoch: int):
    """Minimal ModelMetadata stub for the up-front metadata call."""
    from weatherbrief.fetch.model_status import ModelMetadata

    return ModelMetadata(
        model="x",
        last_init_time=epoch,
        last_availability_time=epoch,
        update_interval_seconds=21600,
    )


def test_fetch_eta_snapshots_runs_models_concurrently_and_inherits_priority():
    """The 3 model passes overlap (Change 1) and the decode priority set on the
    caller's ContextVar reaches each worker thread (Change 1 × Change 2).

    A ``threading.Barrier(3)`` proves concurrency without timing flakiness: a
    serial loop can never get 3 threads to the barrier at once, so it would time
    out and the model would drop out of the result. ``_resolve_priority`` is
    recorded inside each worker to prove ``copy_context`` propagated the
    INTERACTIVE ContextVar across the thread boundary.
    """
    import threading
    from contextvars import copy_context

    from weatherbrief.fetch.grib import (
        DecodePriority,
        _resolve_priority,
        set_decode_priority,
    )
    from weatherbrief.tasks.airport_watchlist import WatchlistAirport

    eta = datetime(2026, 6, 18, 12, 0, 0, tzinfo=timezone.utc)
    airports = [WatchlistAirport(icao="EGTE", lat=50.73, lon=-3.41)]
    meta_map = {m: _meta(int(eta.timestamp())) for m in alt_mod._MODELS}

    barrier = threading.Barrier(len(alt_mod._MODELS), timeout=5)
    resolved: dict[str, int] = {}
    lock = threading.Lock()

    def fake_fetch_forecasts(model, init_time, airports, session, sample_hours=None, **kw):
        # All three model passes must be in-flight at once, or this times out.
        barrier.wait()
        snap = {"icao": airports[0].icao, "model": model, "forecast_hour": eta}
        return [snap], 0

    def fake_grib(model, init_time, airports, session, valid_times, priority=None):
        # Runs on fetch_model_snapshots' own GRIB thread (#635) — a second
        # thread hop the ContextVar has to survive.
        with lock:
            resolved[model] = _resolve_priority(priority)
        return None

    sv = "weatherbrief.tasks.standalone_verification"
    with patch("weatherbrief.fetch.model_status.fetch_model_metadata", return_value=meta_map), \
         patch(f"{sv}._fetch_forecasts_for_model", fake_fetch_forecasts), \
         patch(f"{sv}._fetch_grib_diagnostics", fake_grib), \
         patch(f"{sv}._build_grib_snapshots", return_value=([], set())), \
         patch(f"{sv}._select_ecmwf_grib_run", return_value=None), \
         patch(f"{sv}.select_grib_snapshot_init", return_value=None):
        # Run inside a copied context so set_decode_priority can't leak out.
        # (No GRIB-primary rows, #914: every model reaches the Open-Meteo leg.)
        ctx = copy_context()

        def _run():
            set_decode_priority(DecodePriority.INTERACTIVE)
            return alt_mod._fetch_eta_snapshots(airports, eta)

        by_icao = ctx.run(_run)

    # All three models contributed (barrier did not time out → ran concurrently).
    assert set(by_icao["EGTE"].keys()) == set(alt_mod._MODELS)
    # The INTERACTIVE ContextVar reached every GRIB decode. ECMWF has none on
    # this path (its Open-Meteo fallback carries no cloud-diag GRIB feed).
    assert resolved == {
        m: int(DecodePriority.INTERACTIVE) for m in alt_mod._MODELS if m != "ecmwf"
    }


def test_grib_helper_priority_resolves_contextvar_vs_explicit():
    """``fetch_gfs_cloud_diag`` lets ``priority=None`` fall through to the
    ContextVar (INTERACTIVE for an interactive briefing), while an explicit
    ``BACKGROUND`` (the standalone cycle) still wins over it.
    """
    from contextvars import copy_context

    from weatherbrief.fetch.grib import (
        DecodePriority,
        _resolve_priority,
        set_decode_priority,
    )
    from weatherbrief.tasks.standalone_grib import fetch_gfs_cloud_diag

    seen: list[int] = []

    def fake_dispatch(jobs, *, priority=None, return_exceptions=False, max_inflight=None):
        seen.append(_resolve_priority(priority))
        return [[] for _ in jobs]  # empty decode → helper returns {} without touching GRIB

    def _run():
        set_decode_priority(DecodePriority.INTERACTIVE)
        with patch("weatherbrief.tasks.standalone_grib.is_cached", return_value=True), \
             patch("weatherbrief.fetch.grib._dispatch_decode_parallel", fake_dispatch):
            # Interactive path: no explicit priority → inherits the ContextVar.
            fetch_gfs_cloud_diag("20260618", 0, [6], [50.0], [0.0])
            # Standalone path: explicit BACKGROUND wins over the ContextVar.
            fetch_gfs_cloud_diag(
                "20260618", 0, [6], [50.0], [0.0],
                priority=DecodePriority.BACKGROUND,
            )

    copy_context().run(_run)

    assert seen == [int(DecodePriority.INTERACTIVE), int(DecodePriority.BACKGROUND)]


# ---------------------------------------------------------------------------
# Batched nearest-first fetch with early stop (#271 follow-up)
# ---------------------------------------------------------------------------


def _mk_candidates(specs):
    """Build (candidates, snaps) for the batched-fetch tests.

    ``specs[i]`` is a dict with optional ``qualifies`` / ``major`` flags. Each
    candidate sits a little farther from the destination (EGPF) than the last,
    so the nearest-first sort preserves index order and batch i covers a known
    slice. Qualifying candidates get VFR weather + ILS (likely under both
    regimes); the rest get a sub-minima ceiling but keep their ILS so the
    approach gate does NOT drop them (they're real rows that simply don't
    qualify as an alternate).
    """
    candidates = []
    snaps = {"EGPF": _all_models("EGPF", ceiling=900.0, vis_m=9999.0)}  # MVFR dest
    for i, spec in enumerate(specs):
        icao = f"EGX{i:02d}"
        ap = _FakeAirport(
            icao, 55.87 + 0.05 * (i + 1), -4.43,
            type="large_airport" if spec.get("major") else "small_airport",
            has_approach=True, best_approach="ILS",
        )
        if spec.get("qualifies"):
            snaps[icao] = _all_models(icao, ceiling=5000.0, vis_m=9999.0)
        else:
            snaps[icao] = _all_models(icao, ceiling=300.0, vis_m=9999.0)
        candidates.append((ap, icao))
    return candidates, snaps


def _run_batched(route, candidates, snaps):
    """Drive run_alternates with a *per-batch* fetch side effect.

    Returns ``(result, fetch_calls)`` where ``fetch_calls`` is the list of
    icao-lists passed to each ``_fetch_eta_snapshots`` call — so a test can
    assert how many batches actually hit the network and which airports they
    covered.
    """
    near = [
        {"airport": ap, "enroute_distance_nm": None, "segment_distance_nm": 5.0}
        for ap, _icao in candidates
    ]
    model = _FakeModel(near, all_airports=[])
    calls: list[list[str]] = []

    def fake_fetch(fetch_airports, eta_dt):
        icaos = [a.icao for a in fetch_airports]
        calls.append(icaos)
        return {ic: snaps[ic] for ic in icaos if ic in snaps}

    with patch("weatherbrief.airports._load_airport_model", return_value=model), \
         patch("weatherbrief.airports.get_runway_ends", return_value={}), \
         patch.object(alt_mod, "_fetch_eta_snapshots", side_effect=fake_fetch):
        result = run_alternates(route, DEPARTURE, "/fake/nav.db", now=NOW)
    return result, calls


def test_qualifies_both_regimes_requires_both():
    def mk(**kw):
        return alt_mod.AlternateAirport(
            icao="T", lat=0.0, lon=0.0, distance_from_dest_nm=1.0,
            position="after", flight_category="VFR", **kw,
        )

    # Good weather + ILS → likely under both.
    assert alt_mod._qualifies_both_regimes(
        mk(ceiling_ft=5000, visibility_m=9999, best_approach_type="ILS", has_instrument_approach=True)
    ) is True
    # VFR field, no approach, good weather → visual divert qualifies under both.
    assert alt_mod._qualifies_both_regimes(
        mk(ceiling_ft=5000, visibility_m=9999, best_approach_type=None, has_instrument_approach=False)
    ) is True
    # FAA-only fail (vis below FAA's 2 SM but above EASA's 1500 m) → not both.
    assert alt_mod._qualifies_both_regimes(
        mk(ceiling_ft=5000, visibility_m=2000, best_approach_type="ILS", has_instrument_approach=True)
    ) is False
    # Sub-minima ceiling → unlikely under both.
    assert alt_mod._qualifies_both_regimes(
        mk(ceiling_ft=300, visibility_m=9999, best_approach_type="ILS", has_instrument_approach=True)
    ) is False


def test_batched_fetch_stops_after_close_qualifier():
    # Only the closest candidate qualifies → the first batch is enough; the far
    # candidates are never fetched.
    specs = [{"qualifies": i == 0} for i in range(20)]
    candidates, snaps = _mk_candidates(specs)
    result, calls = _run_batched(_route(), candidates, snaps)

    assert result is not None
    assert len(calls) == 1                       # one batch hit the network
    assert result.candidates_evaluated == alt_mod.ALT_BATCH_SIZE
    fetched = {ic for call in calls for ic in call}
    assert "EGX09" not in fetched                # a batch-2 field stayed untouched


def test_batched_fetch_continues_to_later_batch():
    # Nothing in batch 1 qualifies; a batch-2 field does → exactly two batches.
    specs = [{"qualifies": i == 9} for i in range(20)]
    candidates, snaps = _mk_candidates(specs)
    result, calls = _run_batched(_route(), candidates, snaps)

    assert len(calls) == 2
    assert result.candidates_evaluated == 2 * alt_mod.ALT_BATCH_SIZE


def test_batched_fetch_major_does_not_satisfy_stop():
    # A qualifying *major* in batch 1 must NOT end the search — we keep going
    # until a qualifying non-major (batch 2) is found.
    specs = [{"qualifies": False} for _ in range(20)]
    specs[0] = {"qualifies": True, "major": True}
    specs[9] = {"qualifies": True}
    candidates, snaps = _mk_candidates(specs)
    result, calls = _run_batched(_route(), candidates, snaps)

    assert len(calls) == 2
    assert result.candidates_evaluated == 2 * alt_mod.ALT_BATCH_SIZE
    rows = {a.icao: a for a in result.alternates}
    assert rows["EGX00"].is_major is True        # major returned, just not a stop trigger


def test_batched_fetch_exhausts_when_nothing_qualifies():
    # No qualifying candidate anywhere → fetch every batch up to the cap and
    # return the full set, exactly as before batching.
    specs = [{"qualifies": False} for _ in range(20)]
    candidates, snaps = _mk_candidates(specs)
    result, calls = _run_batched(_route(), candidates, snaps)

    assert len(calls) == 3                        # 8 + 8 + 4
    assert result.candidates_evaluated == 20


def test_assess_threads_aggregation_mode():
    """_assess honors the aggregation mode so run_alternates' preference actually
    changes the destination consensus (PR #346 review — guards the threading)."""
    by_icao = {
        "EGKB": {
            "gfs": _snap("EGKB", "gfs", ceiling=5000.0),
            "icon": _snap("EGKB", "icon", ceiling=4000.0),
            "ecmwf": _snap("EGKB", "ecmwf", ceiling=800.0),  # IFR outlier
        }
    }
    _, maj = alt_mod._assess("EGKB", by_icao, {}, "majority")
    _, wor = alt_mod._assess("EGKB", by_icao, {}, "worst")
    # majority = winning VFR pool (median 4500 ft); worst = IFR (min 800 ft).
    assert maj["flight_category"] == "VFR"
    assert maj["ceiling_ft"] == 4500.0
    assert wor["flight_category"] == "IFR"
    assert wor["ceiling_ft"] == 800.0


def test_assess_leaves_out_models_with_empty_rows():
    """An empty model row (airport outside that model's grid) must not vote VFR."""
    empty = {k: (None if k not in ("icao", "model", "model_init_time", "forecast_hour") else v)
             for k, v in _snap("EGKB", "ecmwf").items()}
    by_icao = {"EGKB": {"gfs": _snap("EGKB", "gfs", ceiling=800.0), "ecmwf": empty}}
    per_model, maj = alt_mod._assess("EGKB", by_icao, {}, "majority")
    assert set(per_model) == {"gfs"}
    assert maj["flight_category"] == "IFR"
    assert alt_mod._assess("EGKB", {"EGKB": {"ecmwf": empty}}, {}, "majority") is None


# ---------------------------------------------------------------------------
# Cross-border operational-friction flag (#344)
# ---------------------------------------------------------------------------


def test_cross_border_red_domestic_fr_diverting_to_uk():
    # A domestic French flight LFAT→LFAC (both FR) offered EGMD (Lydd, GB) as an
    # alternate: an unplanned customs + immigration arrival you didn't prepare
    # for → red. EGMD is a POE → reassurance wording.
    route = RouteConfig(
        name="LFAT-LFAC",
        waypoints=[
            Waypoint(icao="LFAT", name="Le Touquet", lat=50.52, lon=1.62),  # origin FR
            Waypoint(icao="LFAC", name="Calais", lat=50.96, lon=1.95),      # dest FR
        ],
        flight_duration_hours=1.0,
    )
    lfat = _FakeAirport("LFAT", 50.52, 1.62, iso_country="FR")  # origin, for get_airport
    lfac = _FakeAirport("LFAC", 50.96, 1.95, iso_country="FR")  # dest, for get_airport
    egmd = _FakeAirport("EGMD", 50.96, 0.94, iso_country="GB", point_of_entry=True)
    near = [
        {"airport": egmd, "enroute_distance_nm": None, "segment_distance_nm": 10.0},
    ]
    snaps = {"LFAC": _all_models("LFAC"), "EGMD": _all_models("EGMD")}
    result = _run(route, near, snaps, all_airports=[lfat, lfac, egmd])

    assert result is not None
    egmd_alt = next(a for a in result.alternates if a.icao == "EGMD")
    assert egmd_alt.iso_country == "GB"
    flags = [f for f in egmd_alt.operational_flags if f.code == "cross_border"]
    assert len(flags) == 1
    assert flags[0].severity == "red"
    assert "customs and immigration" in flags[0].detail
    assert "from France" in flags[0].detail
    assert "point of entry" in flags[0].detail  # POE reassurance, not "could not verify"


def test_cross_border_no_flag_when_diversion_stays_intra_eu():
    # Regression (user-reported): a France-departed flight LFQA(FR) → LSGS(CH),
    # diverting to LIMW(IT). Origin→alt is FR→IT — both in the EU, zero
    # formalities — so NO flag, even though the alternate is a third country
    # relative to the (CH) destination.
    route = RouteConfig(
        name="LFQA-LSGS",
        waypoints=[
            Waypoint(icao="LFQA", name="Reims", lat=49.31, lon=4.05),   # origin FR
            Waypoint(icao="LSGS", name="Sion", lat=46.22, lon=7.33),    # dest CH
        ],
        flight_duration_hours=1.5,
    )
    lfqa = _FakeAirport("LFQA", 49.31, 4.05, iso_country="FR")
    lsgs = _FakeAirport("LSGS", 46.22, 7.33, iso_country="CH")
    limw = _FakeAirport("LIMW", 45.72, 7.42, iso_country="IT")  # Aosta, IT alt near LSGS
    near = [
        {"airport": limw, "enroute_distance_nm": None, "segment_distance_nm": 15.0},
    ]
    snaps = {"LSGS": _all_models("LSGS"), "LIMW": _all_models("LIMW")}
    result = _run(route, near, snaps, all_airports=[lfqa, lsgs, limw])

    assert result is not None
    limw_alt = next(a for a in result.alternates if a.icao == "LIMW")
    assert limw_alt.operational_flags == []


def test_cross_border_amber_prepared_but_different_country_than_filed():
    # UK→FR filed (prepared for the EU-entry border); divert to a German POE
    # (EDDK). No NEW formality → amber "different country", NOT red. This also
    # proves the DESTINATION country is threaded: origin-only logic would grade
    # GB→DE as a full border → red.
    route = RouteConfig(
        name="EGKB-LFAT",
        waypoints=[
            Waypoint(icao="EGKB", name="Biggin Hill", lat=51.33, lon=0.03),  # origin GB
            Waypoint(icao="LFAT", name="Le Touquet", lat=50.52, lon=1.62),   # dest FR
        ],
        flight_duration_hours=1.0,
    )
    egkb = _FakeAirport("EGKB", 51.33, 0.03, iso_country="GB")
    lfat = _FakeAirport("LFAT", 50.52, 1.62, iso_country="FR")
    eddk = _FakeAirport("EDDK", 50.87, 7.14, iso_country="DE", point_of_entry=True)
    near = [
        {"airport": eddk, "enroute_distance_nm": None, "segment_distance_nm": 15.0},
    ]
    snaps = {"LFAT": _all_models("LFAT"), "EDDK": _all_models("EDDK")}
    result = _run(route, near, snaps, all_airports=[egkb, lfat, eddk])

    assert result is not None
    eddk_alt = next(a for a in result.alternates if a.icao == "EDDK")
    flags = [f for f in eddk_alt.operational_flags if f.code == "cross_border"]
    assert len(flags) == 1
    assert flags[0].severity == "amber"  # softened — not red
    assert "different country" in flags[0].detail
    assert "Germany" in flags[0].detail


def test_no_cross_border_flag_when_country_unknown():
    # If origin or destination country can't be resolved, we can't build the
    # "prepared" baseline — no flag rather than a wrong one.
    route = RouteConfig(
        name="LFAT-LFAC",
        waypoints=[
            Waypoint(icao="LFAT", name="Le Touquet", lat=50.52, lon=1.62),  # origin FR
            Waypoint(icao="LFAC", name="Calais", lat=50.96, lon=1.95),      # dest FR
        ],
        flight_duration_hours=1.0,
    )
    # LFAT (origin) deliberately absent from all_airports → get_airport → None.
    lfac = _FakeAirport("LFAC", 50.96, 1.95, iso_country="FR")
    egmd = _FakeAirport("EGMD", 50.96, 0.94, iso_country="GB", point_of_entry=True)
    near = [
        {"airport": egmd, "enroute_distance_nm": None, "segment_distance_nm": 10.0},
    ]
    snaps = {"LFAC": _all_models("LFAC"), "EGMD": _all_models("EGMD")}
    result = _run(route, near, snaps, all_airports=[lfac, egmd])

    assert result is not None
    egmd_alt = next(a for a in result.alternates if a.icao == "EGMD")
    assert egmd_alt.operational_flags == []


def test_fetch_airports_are_what_the_search_fetches():
    """The flight pre-warm's list (#929): destination, then the candidates in
    the search's batch order, so it warms the files the search reads."""
    from weatherbrief.tasks.alternates import alternates_fetch_airports

    route = _route()
    far = _FakeAirport("EGPN", 55.50, -3.40)
    near_dest = _FakeAirport("EGPK", 55.51, -4.59)
    short = _FakeAirport("EGPT", 55.40, -3.50, longest_runway_length_ft=1200)
    near = [
        {"airport": a, "enroute_distance_nm": 200.0, "segment_distance_nm": 5.0}
        for a in (far, near_dest, short)
    ]
    fetched: list = []

    def _fetch(airports, eta):
        fetched.extend(a.icao for a in airports)
        return {a.icao: _all_models(a.icao) for a in airports}

    model = _FakeModel(near)
    with patch("weatherbrief.airports._load_airport_model", return_value=model), \
         patch("weatherbrief.airports.get_runway_ends", return_value={}), \
         patch.object(alt_mod, "_fetch_eta_snapshots", side_effect=_fetch):
        warm = alternates_fetch_airports(route, "/fake/nav.db")
        run_alternates(
            route=route, target_time=DEPARTURE, airports_db_path="/fake/nav.db", now=NOW,
        )
    assert [a.icao for a in warm] == ["EGPF", "EGPK", "EGPN"]
    assert fetched == [a.icao for a in warm]
