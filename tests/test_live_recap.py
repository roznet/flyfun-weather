"""Debrief slice A1 (#711): per-tick display snapshots, single-tick replay
(``/live/at``), the observed recap and its forecast lane."""

from __future__ import annotations

import gzip
import json
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone

import pytest

from live_scenario_replay import live_response, load_scenario, replay
from test_live_scenarios import LELL_LEMI
from weatherbrief.analysis.flight_progress import FlightProgress
from weatherbrief.models.analysis import RouteConfig
from weatherbrief.models.live import LiveHighlight
from weatherbrief.tasks.live_layer import load_live_history, patch_highlight
from weatherbrief.tasks.live_recap import (
    alert_markers,
    build_recap,
    default_forecast_pack,
    forecast_lane_summary,
    load_forecast_lane,
    summarize_recap,
)
from weatherbrief.tasks.live_snapshots import (
    LIVE_SNAPSHOTS_FILE,
    SNAPSHOT_MAX_BYTES,
    append_snapshot,
    find_tick,
    load_snapshots,
    tick_index,
    tick_view,
)

UTC = timezone.utc

#: Exactly what a snapshot line carries (#711 §1).
SNAPSHOT_KEYS = {
    "type", "v", "tick_at", "pack_timestamp", "pack_dir_name", "radar_time", "progress",
    "live_updated_at", "observations_updated_at", "sigmets_updated_at", "observed_updated_at",
    "glance", "ribbon", "storms", "changes", "last_refresh_delta", "route_sigmets",
    "observed_conditions", "observations", "has_radar_profile",
}


@pytest.fixture(scope="module")
def lell_lemi(tmp_path_factory):
    flight_dir = tmp_path_factory.mktemp("recap") / "u" / "flight"
    ticks = replay(load_scenario(LELL_LEMI), flight_dir)
    return flight_dir, ticks


# --- Snapshots ---------------------------------------------------------------


def test_one_snapshot_per_tick_with_the_listed_blocks_only(lell_lemi):
    flight_dir, ticks = lell_lemi
    snaps = load_snapshots(flight_dir)
    assert [s["tick_at"] for s in snaps] == [t.at.isoformat() for t in ticks]
    for s in snaps:
        assert set(s) == SNAPSHOT_KEYS
        assert s["progress"]["source"] == "plan"
        # Only geometry: the METAR/TAF rows are rebuilt from the history.
        for a in (s["observations"] or {}).get("airports", []):
            assert "metar_raw" not in a and "taf_raw" not in a
    # Flown distance follows the plan through the window.
    flown = [s["progress"]["flown_nm"] for s in snaps]
    assert flown == sorted(flown) and flown[0] == 0.0 and flown[-1] > 0


def test_snapshot_file_stays_small(lell_lemi):
    flight_dir, ticks = lell_lemi
    size = (flight_dir / LIVE_SNAPSHOTS_FILE).stat().st_size
    # Busy SIGMET morning, no radar in the scenario: far under the ~6 KB a
    # tick measured with radar and cells, and the hard cap.
    assert size / len(ticks) < 6_000
    assert size < SNAPSHOT_MAX_BYTES


def test_observed_conditions_keep_summary_and_metadata_not_samples(tmp_path):
    from test_live_history import ROUTE, TS1, _observed
    from weatherbrief.tasks.live_layer import commit_live_update

    pack = tmp_path / "u" / "flight" / TS1.replace(":", "-")
    pack.mkdir(parents=True)
    now = datetime(2026, 10, 1, 9, 0, tzinfo=UTC)
    briefing = {"route": ROUTE, "departure_time": now.isoformat()}
    commit_live_update(pack, briefing_data=briefing, observations=None, sigmets=None,
                       observed=_observed(now, flashes=(3, 0), dbz=(45.0, 20.0)),
                       started_at=now, pack_timestamp=TS1, now=now)
    snap = load_snapshots(pack.parent)[0]
    oc = snap["observed_conditions"]
    assert oc["stations"] and oc["computed_at"]
    for name in ("reflectivity", "lightning"):
        assert oc[name]["valid_time"] and oc[name]["stations"] == []
    assert "summary" in oc and "sources" in oc


def test_cap_stops_appends(tmp_path, monkeypatch, lell_lemi):
    from weatherbrief.tasks import live_snapshots

    _, ticks = lell_lemi
    monkeypatch.setattr(live_snapshots, "SNAPSHOT_MAX_BYTES", 1)
    assert append_snapshot(tmp_path, ticks[0].layer, tick_at=ticks[0].at)
    assert not append_snapshot(tmp_path, ticks[1].layer, tick_at=ticks[1].at)
    assert len(load_snapshots(tmp_path)) == 1


def test_truncated_member_keeps_earlier_ticks(tmp_path, lell_lemi):
    _, ticks = lell_lemi
    for t in ticks[:3]:
        append_snapshot(tmp_path, t.layer, tick_at=t.at)
    path = tmp_path / LIVE_SNAPSHOTS_FILE
    path.write_bytes(path.read_bytes() + gzip.compress(b'{"type":"tick"}\n')[:-6])
    assert len(load_snapshots(tmp_path)) == 3


def test_generated_highlight_is_merged_into_its_tick(tmp_path, lell_lemi):
    from weatherbrief.tasks.live_layer import LIVE_FILE

    _, ticks = lell_lemi
    tick = ticks[5]
    (tmp_path / LIVE_FILE).write_text(tick.layer.model_dump_json())
    append_snapshot(tmp_path, tick.layer, tick_at=tick.at)
    hl = LiveHighlight(text="LEMI now IFR.", model="fixture", facts_hash="x",
                       gate={"g": 1}, generated_at=tick.at + timedelta(seconds=20))
    assert patch_highlight(tmp_path, hl, pack_timestamp=tick.layer.pack_timestamp, as_of=tick.layer.glance.as_of)
    snap = load_snapshots(tmp_path)[0]
    assert snap["glance"]["highlight"]["text"] == "LEMI now IFR."
    assert "gate" not in snap["glance"]["highlight"]


# --- /live/at round trip -----------------------------------------------------


@pytest.mark.parametrize("hhmm", ["05:10", "07:10", "08:30", "09:00"])
def test_live_at_returns_what_live_returned_at_that_tick(lell_lemi, hhmm):
    from weatherbrief.models.live import LiveTickResponse

    flight_dir, ticks = lell_lemi
    tick = next(t for t in ticks if t.at.strftime("%H:%M") == hhmm)
    snap = find_tick(load_snapshots(flight_dir), tick.at)
    replayed = LiveTickResponse(flight_id="fixture-1", **tick_view(flight_dir, snap)).model_dump(mode="json")
    served = live_response(tick)
    # The airport cards' ``airport`` rows (#880) are METAR/TAF rows: like
    # ``route_observations`` they are rebuilt from the history, not stored,
    # so they are compared as rows below.
    cards = {}
    for body in (replayed, served):
        for key in ("departure", "destination"):
            block = (body["glance"] or {}).get(key)
            if block is not None:
                cards.setdefault(key, []).append(block.pop("airport"))
    for key in ("live_updated_at", "route_sigmets", "storms", "glance", "ribbon", "changes",
                "last_refresh_delta", "observed_conditions", "sigmets_updated_at", "observations_updated_at"):
        assert replayed[key] == served[key], key
    for key, (again, first) in cards.items():
        fields = ("icao", "metar_raw", "metar_time", "metar_flight_category", "taf_raw", "metar_sky_text")
        assert (again is None) == (first is None), key
        if first is not None:
            assert [again[f] for f in fields] == [first[f] for f in fields], key

    def rows(body):
        return [
            (a["icao"], a["metar_raw"], a["metar_time"], a["metar_flight_category"], a["taf_raw"])
            for a in body["route_observations"]["airports"]
        ]

    assert rows(replayed) == rows(served)


def test_find_tick_takes_the_last_at_or_before(lell_lemi):
    flight_dir, ticks = lell_lemi
    snaps = load_snapshots(flight_dir)
    assert find_tick(snaps, ticks[3].at + timedelta(minutes=4))["tick_at"] == ticks[3].at.isoformat()
    assert find_tick(snaps, ticks[0].at - timedelta(minutes=1)) is None
    assert len(tick_index(snaps)) == len(ticks)


# --- Recap: the diagonal -----------------------------------------------------

DEP = datetime(2026, 10, 2, 10, 0, tzinfo=UTC)
ROUTE = RouteConfig.model_validate({
    "name": "ZZ recap",
    "waypoints": [
        {"icao": "ZZAA", "name": "A", "lat": 50.0, "lon": 0.0},
        {"icao": "ZZBB", "name": "B", "lat": 50.0, "lon": 2.593},  # 100 NM
    ],
    "cruise_altitude_ft": 6000,
    "flight_duration_hours": 1.0,
})


def _plan(departure=DEP, as_of=None) -> FlightProgress:
    return FlightProgress.from_route(ROUTE, departure, as_of or departure + timedelta(hours=3))


def _snap(tick_at: datetime, radar_lag_min: float, dbz: list[float | None], *, status="measured") -> dict:
    """A snapshot whose radar frame is ``radar_lag_min`` older than the tick,
    with one segment per ``dbz`` value over a 100 NM route."""
    n = len(dbz)
    seg_nm = 100.0 / n
    return {
        "type": "tick", "tick_at": tick_at.isoformat(), "pack_timestamp": "p1",
        "radar_time": (tick_at - timedelta(minutes=radar_lag_min)).isoformat(),
        "progress": {"source": "plan", "flown_nm": None},
        "ribbon": {
            "route_nm": 100.0, "segment_nm": seg_nm, "radar_radius_nm": 5.0,
            "waypoints": [{"icao": "ZZAA", "along_nm": 0.0}, {"icao": "ZZBB", "along_nm": 100.0}],
            "segments": [
                {
                    "index": i, "from_nm": i * seg_nm, "to_nm": (i + 1) * seg_nm,
                    "radar_max_dbz": v, "radar_status": status if v is not None else "no_sample",
                    "lightning": None, "sigmet_ids": [], "storm_ids": [],
                }
                for i, v in enumerate(dbz)
            ],
            "weather": [], "weather_status": "available",
        },
        "storms": {"status": "available", "corridor_nm": 20.0, "storms": []},
    }


def _ticks(values_by_tick: dict[int, list[float]], *, lag=12) -> list[dict]:
    """Ticks every 15 min from DEP - 30 min; each value list is that tick's
    radar per segment."""
    return [_snap(DEP + timedelta(minutes=m), lag, v) for m, v in sorted(values_by_tick.items())]


def test_recap_picks_each_segment_by_radar_time_not_tick_time():
    # Each tick's radar frame is 12 min older than the tick (ticks 09:45,
    # 10:15, ... 11:15; frames 09:33, 10:03, ... 11:03).
    snaps = _ticks({
        -15: [1, 1, 1, 1],
        15: [10, 10, 10, 10],
        30: [20, 20, 20, 20],
        45: [30, 30, 30, 30],
        60: [40, 40, 40, 40],
        75: [50, 50, 50, 50],
    })
    progress = _plan()
    recap = build_recap(snaps, [], progress)
    assert recap["status"] == "ok" and recap["time_base"] == "planned"
    segs = recap["segments"]
    etas = [progress.eta((s["from_nm"] + s["to_nm"]) / 2) for s in segs]

    def nearest(key):
        return [min(snaps, key=lambda sn: abs((datetime.fromisoformat(sn[key]) - t).total_seconds()))
                ["ribbon"]["segments"][0]["radar_max_dbz"] for t in etas]

    assert [s["radar_max_dbz"] for s in segs] == nearest("radar_time") == [10, 20, 30, 40]
    # Matching on the tick time would have shown the second segment as the
    # 10:15 tick's (10:03) frame: the lag is more than a segment.
    assert nearest("tick_at") != nearest("radar_time")
    assert all(s["status"] == "observed" for s in segs)
    assert all(abs(s["gap_min"]) <= 7.5 for s in segs)


@dataclass(frozen=True)
class _LateProgress:
    """An observed-source progress (as #760 will give): took off 30 min late."""

    plan: FlightProgress
    late_min: int = 30
    source: str = "manual"

    @property
    def time_base(self):
        return "observed"

    @property
    def timed(self):
        return True

    @property
    def departed_at(self):
        return self.plan.departed_at + timedelta(minutes=self.late_min)

    @property
    def arrival(self):
        return self.plan.arrival + timedelta(minutes=self.late_min)

    def eta(self, along):
        return replace(self.plan, planned_departure=self.departed_at).eta(along)

    def flown_at(self, t):
        return replace(self.plan, planned_departure=self.departed_at).flown_at(t)

    def planned(self):
        return self.plan


def test_recap_follows_a_late_departure_from_flight_progress():
    # Segment midpoints are passed 7.5, 22.5, 37.5 and 52.5 min after take-off.
    snaps = _ticks({m: [m, m, m, m] for m in range(5, 126, 15)}, lag=0)
    on_time = build_recap(snaps, [], _plan())
    late = build_recap(snaps, [], _LateProgress(_plan()))
    assert late["time_base"] == "observed"
    assert late["departed_at"] == (DEP + timedelta(minutes=30)).isoformat()
    # Each segment comes from about 30 min later.
    assert [s["radar_max_dbz"] for s in on_time["segments"]] == [5, 20, 35, 50]
    assert [s["radar_max_dbz"] for s in late["segments"]] == [35, 50, 65, 80]


def test_cancelled_flight_gets_a_planned_recap():
    snaps = _ticks({m: [m, m, m, m] for m in range(0, 121, 15)}, lag=0)
    recap = build_recap(snaps, [], _LateProgress(_plan()), cancelled=True)
    assert recap["cancelled"] is True
    assert recap["time_base"] == "planned"
    assert recap["departed_at"] == DEP.isoformat()
    assert summarize_recap(recap)["cancelled"] is True


def test_segments_outside_the_recorded_window_are_not_guessed():
    # Recording stops at 10:15; the second half of the route is flown later.
    snaps = _ticks({-30: [5, 5, 5, 5], -15: [5, 5, 5, 5], 0: [5, 5, 5, 5], 15: [5, 5, 5, 5]}, lag=0)
    segs = build_recap(snaps, [], _plan())["segments"]
    assert [s["status"] for s in segs] == ["observed", "observed", "not_reached", "not_reached"]
    assert "radar_max_dbz" not in segs[3]


def test_no_coverage_and_no_sample_stay_distinct_from_nothing_detected():
    snaps = [
        _snap(DEP + timedelta(minutes=m), 0, [None, 0.0, 0.0, 0.0], status="measured")
        for m in range(0, 61, 15)
    ]
    for s in snaps:
        s["ribbon"]["segments"][2]["radar_status"] = "no_coverage"
        s["ribbon"]["segments"][2]["radar_max_dbz"] = None
    recap = build_recap(snaps, [], _plan())
    statuses = [s["radar_status"] for s in recap["segments"]]
    assert statuses == ["no_sample", "measured", "no_coverage", "measured"]
    summary = summarize_recap(recap)
    assert summary["segments_radar_unavailable"] == 2
    assert summary["max_radar"]["dbz"] == 0.0


def test_status_without_recording():
    assert build_recap([], [], _plan())["status"] == "no_live_window"
    rec = build_recap([], [{"type": "pack", "tick_at": DEP.isoformat()}], _plan())
    assert rec["status"] == "not_recorded" and "not recorded" in rec["message"]
    assert build_recap(_ticks({0: [1]}), [], None)["status"] == "untimed"
    assert summarize_recap(build_recap([], [], _plan())) is None


# --- Alert markers -----------------------------------------------------------


def test_alert_markers_match_the_change_records(lell_lemi):
    flight_dir, ticks = lell_lemi
    history = load_live_history(flight_dir)
    progress = FlightProgress.from_route(
        RouteConfig.model_validate(ticks[0].briefing["route"]),
        datetime.fromisoformat(ticks[0].briefing["departure_time"]), ticks[-1].at,
    )
    markers = alert_markers(history, progress)
    events = [r for r in history if r.get("type") == "event"]
    assert len(markers) == len(events) > 0
    for m, r in zip(markers, events):
        assert m["at"] == r["tick_at"]
        assert m["message"] == r["change"]["message"]
        assert m["tier"] == r["change"]["tier"]
        assert m["event"] == ("raised" if r["event"] == "appeared" else "cleared")
        assert m["aircraft_nm"] == pytest.approx(round(progress.flown_at(datetime.fromisoformat(r["tick_at"])), 1))


# --- Forecast lane -----------------------------------------------------------


def _manifest():
    from weatherbrief.models.advisories import RouteAdvisoriesManifest

    return RouteAdvisoriesManifest.model_validate({
        "total_distance_nm": 100.0, "models": ["gfs", "ecmwf"], "aggregation": "worst",
        "advisories": [{
            "advisory_id": "icing", "aggregate_status": "amber", "representative_model": "gfs",
            "per_model": [
                {"model": "gfs", "status": "amber", "highlights": {"ribbon": [
                    {"dist_from_nm": 0, "dist_to_nm": 40, "severity": "green"},
                    {"dist_from_nm": 40, "dist_to_nm": 100, "severity": "amber"},
                ]}},
                {"model": "ecmwf", "status": "green"},
            ],
        }],
    })


def test_forecast_lane_is_written_with_the_advisories(tmp_path):
    from weatherbrief.tasks.artifacts import save_advisory_artifacts

    save_advisory_artifacts(tmp_path, _manifest())
    lane = json.loads((tmp_path / "forecast_lane.json").read_text())
    assert lane == forecast_lane_summary(_manifest())
    icing = lane["advisories"][0]
    assert icing["per_model"][0]["ribbon"] == [[0, 40, "green"], [40, 100, "amber"]]
    assert icing["per_model"][1]["ribbon"] == []
    assert (tmp_path / "forecast_lane.json").stat().st_size < 5_000


def test_forecast_lane_falls_back_to_the_manifest_for_older_packs(tmp_path):
    (tmp_path / "route_advisories.json").write_text(_manifest().model_dump_json())
    assert load_forecast_lane(tmp_path) == forecast_lane_summary(_manifest())
    assert load_forecast_lane(tmp_path / "missing") is None


def test_default_pack_is_newest_before_departure():
    p = [(DEP - timedelta(hours=h), None) for h in (30, 5, 1)] + [(DEP + timedelta(hours=1), None)]
    assert default_forecast_pack(p, DEP)[0] == DEP - timedelta(hours=1)
    assert default_forecast_pack(p, DEP - timedelta(days=3)) is None
    assert default_forecast_pack(p, None) is None


def test_summary_only_after_departure():
    snaps = _ticks({m: [m, m, m, m] for m in range(5, 126, 15)}, lag=0)
    recap = build_recap(snaps, [], _plan())
    s = summarize_recap(recap)
    assert s["status"] == "ok" and s["segments_observed"] == 4
    assert s["max_radar"]["dbz"] == 50
    assert s["time_base"] == "planned"


def test_partial_member_mid_file_loses_only_itself(tmp_path, lell_lemi):
    """A crash mid-append leaves a cut-short member; the next append lands
    right after it. Later ticks must still read (review on #773)."""
    _, ticks = lell_lemi
    path = tmp_path / LIVE_SNAPSHOTS_FILE
    append_snapshot(tmp_path, ticks[0].layer, tick_at=ticks[0].at)
    path.write_bytes(path.read_bytes() + gzip.compress(b'{"type":"tick","tick_at":"x"}\n' * 50)[:-20])
    append_snapshot(tmp_path, ticks[1].layer, tick_at=ticks[1].at)
    append_snapshot(tmp_path, ticks[2].layer, tick_at=ticks[2].at)
    assert [s["tick_at"] for s in load_snapshots(tmp_path)] == [t.at.isoformat() for t in ticks[:3]]


def test_failed_append_is_rolled_back(tmp_path, lell_lemi, monkeypatch):
    from weatherbrief.tasks import live_snapshots

    _, ticks = lell_lemi
    append_snapshot(tmp_path, ticks[0].layer, tick_at=ticks[0].at)
    size = (tmp_path / LIVE_SNAPSHOTS_FILE).stat().st_size

    def boom(data, compresslevel=6):
        raise OSError("disk full")

    monkeypatch.setattr(live_snapshots.gzip, "compress", boom)
    assert not append_snapshot(tmp_path, ticks[1].layer, tick_at=ticks[1].at)
    assert (tmp_path / LIVE_SNAPSHOTS_FILE).stat().st_size == size


def test_tick_view_without_pack_name_does_not_read_the_flight_dir(lell_lemi):
    flight_dir, _ = lell_lemi
    snap = dict(load_snapshots(flight_dir)[3], pack_dir_name=None)
    view = tick_view(flight_dir, snap)
    assert view["changes"] is not None


def test_tick_view_degrades_on_a_snapshot_the_models_no_longer_accept(lell_lemi):
    flight_dir, _ = lell_lemi
    snap = dict(load_snapshots(flight_dir)[3], changes={"changes": [{"key": "x"}]})
    assert tick_view(flight_dir, snap)["changes"] is None


def test_recap_response_tolerates_an_off_shape_weather_profile():
    """#769: a stored band whose profile entries are not the ribbon's
    [along, lo, hi] triples must not 500 the typed /recap."""
    from weatherbrief.models.live import RecapResponse

    body = {
        "flight_id": "zz", "note": "", "status": "ok",
        "weather": [{"id": "rain-1", "tier": "rain", "from_nm": 0, "to_nm": 10,
                     "profile": [[5.0, 1.0], [6.0, 1.0, 2.0, 3.0]], "tick_at": "2026-06-12T10:00:00+00:00"}],
    }
    resp = RecapResponse.model_validate(body)
    assert resp.weather[0].profile == [[5.0, 1.0], [6.0, 1.0, 2.0, 3.0]]


def test_recap_response_drops_only_the_unreadable_stored_entries():
    """#769 follow-up: a null or non-numeric value in one stored stretch,
    band or storm drops that entry, not the whole /recap."""
    from weatherbrief.models.live import LiveTickEntry, RecapResponse

    body = {
        "flight_id": "zz", "note": "", "status": "ok",
        "segments": [
            {"from_nm": 0, "to_nm": 10, "status": "observed"},
            {"from_nm": None, "to_nm": 20, "status": "observed"},
        ],
        "weather": [
            {"id": "rain-1", "profile": [[5.0, 1.0, 2.0]]},
            {"id": "rain-2", "profile": [[5.0, None, 2.0]]},
        ],
        "storms": [{"id": "s1", "peak_dbz": 45}, {"id": "s2", "peak_dbz": "high"}],
    }
    resp = RecapResponse.model_validate(body)
    assert [s.from_nm for s in resp.segments] == [0]
    assert [w.id for w in resp.weather] == ["rain-1"]
    assert [s.id for s in resp.storms] == ["s1"]

    tick = LiveTickEntry.model_validate(
        {"tick_at": "t", "segments": [{"from_nm": 0, "to_nm": 5}, {"from_nm": "x", "to_nm": 5}]}
    )
    assert len(tick.segments) == 1


def test_tick_index_flags_the_ticks_where_the_alerts_changed():
    """#769 stepper: jump between alert changes, not every tick still showing one."""
    def snap(at, *alerts, highlight=(), to="IFR"):
        changes = ([{"key": k, "tier": "alert", "from_value": "VFR", "to_value": to} for k in alerts]
                   + [{"key": k, "tier": "highlight"} for k in highlight])
        return {"tick_at": at, "changes": {"alert_count": len(alerts), "changes": changes}}

    snaps = [
        snap("t0"),
        snap("t1", "metar:EGKB"),
        snap("t2", "metar:EGKB", highlight=("wind:EGKB",)),
        snap("t3", "metar:EGKB", "taf:EGKB"),
        snap("t4", "taf:EGKB"),
        snap("t5", "taf:EGKB"),
        snap("t6", "taf:EGKB", to="MVFR"),  # same alert, new value: a new moment
        {"tick_at": "t7", "changes": None},
    ]
    assert [t["alert_changed"] for t in tick_index(snaps)] == [False, True, False, True, True, False, True, True]


def test_snapshot_keeps_the_terminal_proxy_past_live_json(tmp_path):
    """The proxy a field without reports was read through (#767) lives in
    ``live.json``, which goes at T1: the snapshot keeps it, so a replay and
    the debrief still read EGTF via EGLL after that."""
    from weatherbrief.debriefs.report import load_proxies
    from weatherbrief.models.live import LiveLayer
    from weatherbrief.models.observations import AirportObservation, ObsProxy, RouteObservations
    from weatherbrief.tasks.live_snapshots import observations_as_of, snapshot_record

    at = datetime(2026, 10, 31, 10, 57, tzinfo=UTC)
    obs = RouteObservations(
        corridor_nm=10, fetch_time=at, airports_found=2, airports_with_metar=1, airports_with_taf=1,
        airports=[
            AirportObservation(icao="EGTF", distance_from_route_nm=0, nearest_waypoint_icao="EGTF",
                               metar_proxy=ObsProxy(icao="EGLL", distance_nm=8.2, source="auto")),
            AirportObservation(icao="EGLL", distance_from_route_nm=8.2, nearest_waypoint_icao="EGTF"),
        ],
    )
    layer = LiveLayer(flight_id="f", pack_timestamp=at.isoformat(), pack_dir_name="p", route_observations=obs)
    snap = snapshot_record(layer, tick_at=at)
    egtf = snap["observations"]["airports"][0]
    assert egtf["metar_proxy"]["icao"] == "EGLL" and egtf["taf_proxy"] is None
    rebuilt = observations_as_of([], snap)
    assert rebuilt.airport("EGTF").metar_proxy.icao == "EGLL"

    # No live.json (purged at T1): the report reads the proxy from the snapshot.
    flight_dir = tmp_path / "flight"
    flight_dir.mkdir()
    with gzip.open(flight_dir / LIVE_SNAPSHOTS_FILE, "wt") as f:
        f.write(json.dumps(snap) + "\n")
    assert load_proxies(flight_dir) == {"EGTF": ("EGLL", None)}


# --- Radar heights in the snapshots (#1135) -----------------------------------


def _radar_profile(t: datetime, route_nm: int = 207):
    """A plausible profile: one column per NM, rain in bands with tops that
    vary, not seen below the lowest beam and above the highest. Sized like
    the real 207 NM measurement (~22 KB of JSON)."""
    import random

    from weatherbrief.models.observed import (
        RADAR_CLEAR, RADAR_NOT_SEEN, ObservedRadarProfile, ObservedRadarSite,
    )

    rng = random.Random(1135)
    cols, echo, capped, core, ages = [], [], [], [], []
    for i in range(route_nm + 1):
        below = rng.randint(1, 4)
        wet = 0 < (i // 15) % 3 < 3 and rng.random() < 0.8
        rows = [[RADAR_NOT_SEEN, below]]
        used = below
        if wet:
            for _ in range(rng.randint(2, 6)):
                n = rng.randint(1, 4)
                rows.append([rng.randint(12, 48), n])
                used += n
        top = used
        above = rng.randint(5, 20)
        rows.append([RADAR_CLEAR, 80 - used - above])
        rows.append([RADAR_NOT_SEEN, above])
        cols.append(rows)
        echo.append(top * 500 if wet else None)
        capped.append(False)
        core.append(None)
        ages.append(round(rng.uniform(2, 14), 1))
    return ObservedRadarProfile(
        valid_time=t - timedelta(minutes=4), oldest_scan_time=t - timedelta(minutes=14), age_minutes=4.0,
        distances_nm=[float(i) for i in range(route_nm + 1)], columns=cols,
        echo_top_ft=echo, echo_top_capped=capped, core_top_ft=core, core_top_capped=capped,
        column_age_minutes=ages, seen_fraction=0.9,
        radars=[ObservedRadarSite(id="zzrad1", name="ZZ radar", lat=50.0, lon=1.0, sweeps=10)],
    )


def _with_profile(layer, t: datetime, *, profile=True, reason=None):
    from test_live_history import _observed

    oc = _observed(t)
    oc.radar_profile = _radar_profile(t) if profile else None
    oc.radar_profile_reason = reason
    return layer.model_copy(update={"observed_conditions": oc})


def test_radar_profile_round_trips_through_live_at(tmp_path, lell_lemi):
    from weatherbrief.models.live import LiveTickResponse
    from weatherbrief.tasks.live_snapshots import _PROFILE_LINE, _read_lines

    _, ticks = lell_lemi
    tick = ticks[5]
    layer = _with_profile(tick.layer, tick.at)
    assert append_snapshot(tmp_path, layer, tick_at=tick.at)
    # The readers match the profile line by this text, not by parsing it.
    line = _read_lines(tmp_path / LIVE_SNAPSHOTS_FILE)[1]
    assert line.startswith(_PROFILE_LINE + f'"tick_at":"{tick.at.isoformat()}",')
    snap = load_snapshots(tmp_path)[0]
    # Not parsed by the readers that load every tick, only for /live/at.
    assert snap["has_radar_profile"] and "radar_profile" not in snap["observed_conditions"]
    replayed = LiveTickResponse(flight_id="fixture-1", **tick_view(tmp_path, snap))
    assert replayed.observed_conditions.radar_profile == layer.observed_conditions.radar_profile
    assert replayed.observed_conditions.radar_profile_reason is None
    # The per-station samples are still left out.
    assert replayed.observed_conditions.reflectivity.stations == []


def test_reason_without_profile_is_kept(tmp_path, lell_lemi):
    _, ticks = lell_lemi
    tick = ticks[5]
    append_snapshot(tmp_path, _with_profile(tick.layer, tick.at, profile=False,
                                            reason="no open radar within 150 km"), tick_at=tick.at)
    snap = load_snapshots(tmp_path)[0]
    assert not snap["has_radar_profile"]
    assert snap["observed_conditions"]["radar_profile_reason"] == "no open radar within 150 km"


def test_snapshot_with_radar_profile_stays_small(tmp_path, lell_lemi):
    # The lell_lemi bound above has no profile. With a 207 NM one each tick
    # grows by the profile's ~3-4 KB gzipped, not more.
    _, ticks = lell_lemi
    for t in ticks:
        append_snapshot(tmp_path, _with_profile(t.layer, t.at), tick_at=t.at)
    size = (tmp_path / LIVE_SNAPSHOTS_FILE).stat().st_size
    assert all(s["has_radar_profile"] for s in load_snapshots(tmp_path))
    assert size / len(ticks) < 6_000 + 5_000


def test_over_the_profile_limit_ticks_are_kept_without_the_profile(tmp_path, monkeypatch, lell_lemi):
    from weatherbrief.tasks import live_snapshots
    from weatherbrief.tasks.live_snapshots import RADAR_PROFILE_NOT_KEPT

    _, ticks = lell_lemi
    first = append_snapshot(tmp_path, _with_profile(ticks[0].layer, ticks[0].at), tick_at=ticks[0].at)
    limit = (tmp_path / LIVE_SNAPSHOTS_FILE).stat().st_size
    monkeypatch.setattr(live_snapshots, "SNAPSHOT_PROFILE_MAX_BYTES", limit)
    assert first
    assert append_snapshot(tmp_path, _with_profile(ticks[1].layer, ticks[1].at), tick_at=ticks[1].at)
    # A tick without a profile keeps its own reason, even over the limit.
    assert append_snapshot(tmp_path, _with_profile(ticks[2].layer, ticks[2].at, profile=False,
                                                   reason="no recent volumes"), tick_at=ticks[2].at)
    snaps = load_snapshots(tmp_path)
    assert [s["has_radar_profile"] for s in snaps] == [True, False, False]
    a, b, c = (tick_view(tmp_path, s)["observed_conditions"] for s in snaps)
    assert a["radar_profile"] and a["radar_profile_reason"] is None
    assert b.get("radar_profile") is None and b["radar_profile_reason"] == RADAR_PROFILE_NOT_KEPT
    # Everything else of the tick is still recorded.
    assert b["summary"] == a["summary"] and b["computed_at"]
    assert c.get("radar_profile") is None and c["radar_profile_reason"] == "no recent volumes"


def test_index_and_recap_do_not_carry_the_profile(tmp_path, lell_lemi):
    # Nor parse it: load_snapshots skips the profile lines (#1135).
    _, ticks = lell_lemi
    for t in ticks[:4]:
        append_snapshot(tmp_path, _with_profile(t.layer, t.at), tick_at=t.at)
    snaps = load_snapshots(tmp_path)
    assert "radar_profile" not in json.dumps(tick_index(snaps, segments=True))
    progress = FlightProgress.from_route(ROUTE, ticks[0].at, ticks[3].at)
    assert "radar_profile" not in json.dumps(build_recap(snaps, [], progress), default=str)


def test_snapshot_written_before_radar_heights_still_opens(tmp_path, lell_lemi):
    from weatherbrief.models.live import LiveTickResponse

    _, ticks = lell_lemi
    tick = ticks[5]
    append_snapshot(tmp_path, _with_profile(tick.layer, tick.at), tick_at=tick.at)
    snap = load_snapshots(tmp_path)[0]
    snap.pop("has_radar_profile")
    snap["observed_conditions"].pop("radar_profile_reason")
    replayed = LiveTickResponse(flight_id="fixture-1", **tick_view(tmp_path, snap))
    assert replayed.observed_conditions.radar_profile is None
    assert replayed.observed_conditions.radar_profile_reason is None


def test_recap_carries_the_on_track_band_and_older_ticks_lack_it():
    """#1145: the band's fields ride along with the 10 NM ones; a tick
    recorded before the band leaves them None (no "en route" claim)."""
    snaps = _ticks({0: [45, 45, 5, 5], 15: [45, 45, 5, 5], 30: [45, 45, 5, 5], 45: [45, 45, 5, 5]}, lag=0)
    for s in snaps[:2]:
        s["ribbon"]["radar_track_nm"] = 3.0
        for seg in s["ribbon"]["segments"]:
            seg["radar_track_status"], seg["radar_track_dbz"] = "measured", 6.5
    recap = build_recap(snaps, [], _plan())
    segs = recap["segments"]
    assert [s["radar_track_status"] for s in segs[:2]] == ["measured", "measured"]
    assert segs[0]["radar_track_dbz"] == 6.5
    assert all(s.get("radar_track_status") is None for s in segs[2:])
