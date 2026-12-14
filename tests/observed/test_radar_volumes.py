"""Observed radar heights on the cross-section (#1093): radar selection, beam
geometry, the ODIM polar reader, the route profile, the collector and the
payload wiring. All offline, on synthetic ODIM files (``odim_polar.py``)."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qs, unquote, urlparse

import numpy as np
import pytest

from weatherbrief.models.analysis import RouteConfig, Waypoint
from weatherbrief.models.observed import RADAR_CLEAR, RADAR_NOT_SEEN, ObservedConditions
from weatherbrief.observed import radar_profile as rp
from weatherbrief.observed.radar_sites import RadarSite, _parse_api, load_sites, select_radars
from weatherbrief.observed.volumes import (
    VolumeCollector,
    VolumeStore,
    note_demand,
    parse_key,
    read_demand,
    read_sweeps,
)

from .odim_polar import key_name, sweep_array, write_odim

NOW = datetime(2026, 12, 13, 21, 10, tzinfo=timezone.utc)
SCAN_TIME = datetime(2026, 12, 13, 21, 0, tzinfo=timezone.utc)

# Fictional radar "zzrad" at 50N 2E, 100 m; the route runs due east from
# ~21 km to ~143 km away from it.
RADAR = RadarSite("zzrad", "Test", 2.0, 50.0)
FAR = RadarSite("zzfar", "Far", 4.5, 50.0)
ROUTE = RouteConfig(
    name="ZZ test",
    waypoints=[
        Waypoint(icao="ZZAA", name="West", lat=50.0, lon=2.3),
        Waypoint(icao="ZZBB", name="East", lat=50.0, lon=4.0),
    ],
    cruise_altitude_ft=8000,
)
ELEVATIONS = (0.5, 1.5, 3.0, 6.0)


def _scene_sweeps(*, nodata_low=False):
    """40 dBZ from 60 to 80 km on every ray and tilt, a 50 dBZ core at
    70-75 km on the two lowest; undetect elsewhere; bins to 250 km."""
    sweeps = []
    for elev in ELEVATIONS:
        echoes = [(40.0, 60.0, 80.0, 0.0, 360.0)]
        if elev < 2:
            echoes.append((50.0, 70.0, 75.0, 0.0, 360.0))
        nodata = (100, 120) if (nodata_low and elev == 0.5) else None
        sweeps.append({
            "elangle": elev,
            "time": SCAN_TIME + timedelta(seconds=30 * ELEVATIONS.index(elev)),
            "data": sweep_array(360, 250, 1000.0, echoes, nodata),
            "rscale": 1000.0,
        })
    return sweeps


def _write_scene(store_root, node="zzrad", lat=50.0, lon=2.0, **kw):
    name = key_name(node, SCAN_TIME, list(ELEVATIONS))
    return write_odim(store_root / node / name, node=node, lat=lat, lon=lon, height_m=100.0,
                      sweeps=_scene_sweeps(**kw))


def _columns_at(distances_km):
    """Columns due east of the radar at these ground distances."""
    lons = [2.0 + d / (111.32 * np.cos(np.radians(50.0))) for d in distances_km]
    return rp.RouteColumns(np.full(len(lons), 50.0), np.array(lons), np.array(distances_km) / 1.852)


def _row(ft):
    return int(ft // rp.ALT_STEP_FT)


# --- selection and geometry --------------------------------------------------


def test_seed_sites_and_api_parse():
    from weatherbrief.observed.radar_sites_seed import RADAR_SITES_SEED

    assert len(RADAR_SITES_SEED) == 151
    parsed = _parse_api({"features": [
        {"id": "0-276-0-deoft", "geometry": {"coordinates": [8.71, 49.98]}, "properties": {"name": "[deoft]"}},
        {"id": "0-20010-0-OPERA", "geometry": {"coordinates": [9.3, 49.6]}, "properties": {"name": "OPERA"}},
        {"id": "0-250-0-frabb", "geometry": {"coordinates": [1.83, 50.14]}, "properties": {"name": "[frabb] Abbeville"}},
    ]})
    assert [(s.node, s.name, s.country) for s in parsed] == [("deoft", "", "DE"), ("frabb", "Abbeville", "FR")]


def test_select_radars_uk_route_sees_only_the_continent(tmp_path):
    # Elstree to Le Touquet: the research found frabb and bejab only.
    route = RouteConfig(name="ZZ uk", waypoints=[
        Waypoint(icao="EGTR", name="Elstree", lat=51.655, lon=-0.326),
        Waypoint(icao="LFAT", name="Le Touquet", lat=50.517, lon=1.627),
    ])
    cols = rp.route_columns(route)
    nodes = [s.node for s, _ in select_radars(cols.lats, cols.lons, load_sites(tmp_path))]
    assert set(nodes) == {"frabb", "bejab"}
    assert nodes[0] == "frabb"  # nearest first


def test_select_radars_frankfurt_copenhagen():
    route = RouteConfig(name="ZZ de", waypoints=[
        Waypoint(icao="EDFE", name="Egelsbach", lat=49.961, lon=8.644),
        Waypoint(icao="EKRK", name="Roskilde", lat=55.586, lon=12.131),
    ])
    cols = rp.route_columns(route)
    nodes = {s.node for s, _ in select_radars(cols.lats, cols.lons)}
    assert {"deoft", "dkste", "dehnr", "deboo", "deros", "dksam"} <= nodes
    assert "frabb" not in nodes


@pytest.mark.parametrize("km, ft", [(50, 1900), (100, 4800), (150, 8600)])
def test_beam_height_matches_standard_refraction(km, ft):
    h, r = rp.beam_geometry(km, 0.5)
    assert float(h) * rp.FT_PER_M == pytest.approx(ft, abs=60)
    assert float(r) == pytest.approx(km * 1000, rel=0.002)


# --- reader -------------------------------------------------------------------


def test_read_sweeps_picks_dbzh_and_keeps_masks_apart(tmp_path):
    path = _write_scene(tmp_path, nodata_low=True)
    sweeps = read_sweeps(path)
    assert [s.elevation_deg for s in sweeps] == list(ELEVATIONS)
    low = sweeps[0]
    assert low.node == "zzrad" and low.height_m == 100.0 and low.nrays == 360 and low.nbins == 250
    assert low.scan_time == SCAN_TIME
    assert np.nanmax(low.dbz) == pytest.approx(50.0)
    assert low.nodata[:, 105].all() and not low.undetect[:, 105].any()
    assert low.undetect[:, 30].all() and np.isnan(low.dbz[:, 30]).all()
    assert low.dbz[0, 65] == pytest.approx(40.0)


def test_read_sweeps_scan_file_and_startaz(tmp_path):
    data = sweep_array(360, 100, 500.0, [(30.0, 10.0, 20.0, 90.0, 100.0)])
    path = write_odim(tmp_path / "x.h5", node="zzone", lat=1.0, lon=2.0, height_m=5.0, obj="SCAN",
                      extra_quantity=None,
                      sweeps=[{"elangle": 2.5, "time": SCAN_TIME, "data": data, "rscale": 500.0,
                               "startazA_first": 359.5}])
    (sweep,) = read_sweeps(path)
    assert sweep.az_offset_deg == pytest.approx(359.5)
    assert sweep.rscale_m == 500.0
    assert read_sweeps(path, quantity="VRADH") == []


def test_parse_key_variants():
    assert parse_key("deoft@20261213T2100@0.5@DBZH.h5")[2] == (0.5,)
    node, when, elevs, qs = parse_key(
        "dkste@20261213T2100@0.48_0.65_0.96@DBZH_LDR_PHIDP.h5")
    assert node == "dkste" and when.hour == 21 and elevs == (0.48, 0.65, 0.96) and "DBZH" in qs
    assert parse_key("frabb@20261213T2100@7.5@DBZH_TH_VRADH.h5")[3] == ("DBZH", "TH", "VRADH")
    assert parse_key("README.txt") is None


# --- profile -------------------------------------------------------------------


def test_profile_three_states_tops_and_cap(tmp_path):
    path = _write_scene(tmp_path)
    sweeps = read_sweeps(path)
    cols = _columns_at([30.0, 72.0, 230.0])
    profile = rp.build_profile(cols, [(RADAR, sweeps)], NOW)
    assert profile is not None
    grid = np.array([_decode(c) for c in profile.columns])
    nrows = profile.alt_top_ft // profile.alt_step_ft
    assert grid.shape == (3, nrows)

    near, echo, out = grid
    # 30 km: below the lowest beam is not seen, the beams see clear air,
    # above the highest tilt is not seen again. Never clear by default.
    assert near[0] == RADAR_NOT_SEEN
    assert near[_row(1500)] == RADAR_CLEAR
    assert near[_row(30000)] == RADAR_NOT_SEEN
    assert profile.echo_top_ft[0] is None
    # 72 km: the core on the low tilts, 40 dBZ to the top tilt, the echo top
    # capped because nothing is seen above it.
    assert echo.max() == 50
    assert profile.core_top_ft[1] is not None and profile.core_top_ft[1] < profile.echo_top_ft[1]
    h6, r6 = rp.beam_geometry(72.0, 6.0)
    top6 = (100.0 + float(h6) + float(r6) * np.tan(np.radians(0.5))) * rp.FT_PER_M
    assert abs(profile.echo_top_ft[1] - top6) <= profile.alt_step_ft
    assert profile.echo_top_capped[1] is True
    # 230 km: beyond the sampling range, nothing seen at all.
    assert (out == RADAR_NOT_SEEN).all()
    assert profile.column_age_minutes[2] is None
    assert profile.column_age_minutes[1] == pytest.approx(10.0, abs=2.0)
    assert profile.seen_fraction == pytest.approx(2 / 3, abs=0.01)
    assert profile.radars[0].id == "zzrad" and profile.radars[0].sweeps == 4
    assert all(sum(n for _, n in col) == nrows for col in profile.columns)


def test_nodata_bin_is_not_seen_not_clear(tmp_path):
    sweeps = read_sweeps(_write_scene(tmp_path, nodata_low=True))
    cols = _columns_at([110.0])
    with_nodata = np.array(_decode(rp.build_profile(cols, [(RADAR, sweeps)], NOW).columns[0]))
    clean = np.array(_decode(rp.build_profile(cols, [(RADAR, read_sweeps(_write_scene(tmp_path / "b")))], NOW).columns[0]))
    h, _ = rp.beam_geometry(110.0, 0.5)
    centre = _row((100.0 + float(h)) * rp.FT_PER_M)
    assert clean[centre] == RADAR_CLEAR
    assert with_nodata[centre] == RADAR_NOT_SEEN


def test_nearest_radar_wins_and_far_one_fills(tmp_path):
    near = read_sweeps(_write_scene(tmp_path))
    # A second radar ~107 km east of the column, with no echo at all.
    far_sweeps = [{"elangle": e, "time": SCAN_TIME, "data": sweep_array(360, 250, 1000.0), "rscale": 1000.0}
                  for e in ELEVATIONS]
    far = read_sweeps(write_odim(tmp_path / "zzfar.h5", node="zzfar", lat=50.0, lon=4.5, height_m=100.0,
                                 sweeps=far_sweeps))
    cols = _columns_at([72.0])
    profile = rp.build_profile(cols, [(FAR, far), (RADAR, near)], NOW)
    col = np.array(_decode(profile.columns[0]))
    assert col.max() == 50  # the near radar's echo, not the far one's clear air
    # Above the near radar's top tilt the far radar's 6° beam fills with
    # clear air; the gap between its 3° and 6° beams stays not seen, so the
    # echo top right below that gap is still capped.
    assert col[_row(38000)] == RADAR_CLEAR
    assert col[_row(profile.echo_top_ft[0])] == RADAR_NOT_SEEN
    assert profile.echo_top_capped[0] is True
    assert [r.id for r in profile.radars] == ["zzfar", "zzrad"]


def test_old_sweeps_are_ignored(tmp_path):
    store = VolumeStore(tmp_path)
    _write_scene(tmp_path)
    assert store.sweeps_for("zzrad", NOW)
    assert store.sweeps_for("zzrad", NOW + timedelta(minutes=30)) == []


def test_build_route_profile_from_store(tmp_path):
    store = VolumeStore(tmp_path)
    _write_scene(tmp_path)
    profile, reason = rp.build_route_profile(ROUTE, NOW, store=store, sites=[RADAR])
    assert reason is None and profile is not None
    assert profile.distances_nm[0] == 0.0
    assert profile.echo_top_ft and any(t is not None for t in profile.echo_top_ft)
    # JSON stays small: a ~65 NM route.
    assert len(profile.model_dump_json()) < 30_000
    none, why = rp.build_route_profile(ROUTE, NOW, store=store, sites=[RadarSite("zzx", "", 30.0, 10.0)])
    assert none is None and "150 km" in why
    none, why = rp.build_route_profile(ROUTE, NOW + timedelta(hours=1), store=store, sites=[RADAR])
    assert none is None and "no recent" in why


def test_payload_carries_profile_only_when_asked(tmp_path, monkeypatch):
    from weatherbrief.observed import payload
    from weatherbrief.observed.frames import FrameStore

    store = VolumeStore(tmp_path / "volumes")
    _write_scene(tmp_path / "volumes")
    monkeypatch.setattr("weatherbrief.observed.volumes.volumes_root", lambda *a: tmp_path / "volumes")
    monkeypatch.setattr("weatherbrief.observed.radar_sites.volumes_root", lambda *a: tmp_path / "volumes")
    monkeypatch.setattr("weatherbrief.observed.radar_sites.load_sites", lambda *a, **k: [RADAR])
    frames = FrameStore(tmp_path / "frames")
    plain = payload.build_observed_conditions(ROUTE, store=frames, now=NOW, sources=())
    assert plain.radar_profile is None and plain.radar_profile_reason is None
    with_profile = payload.build_observed_conditions(ROUTE, store=frames, now=NOW, sources=(), radar_profile=True)
    assert with_profile.radar_profile is not None
    assert store.list("zzrad")
    # Round-trips through the stored JSON shape.
    again = ObservedConditions.model_validate_json(with_profile.model_dump_json())
    assert again.radar_profile.columns == with_profile.radar_profile.columns


# --- demand and collector -----------------------------------------------------


def test_demand_merges_and_expires(tmp_path):
    note_demand(["deoft"], NOW, tmp_path)
    note_demand(["frabb"], NOW + timedelta(minutes=10), tmp_path)
    live = read_demand(NOW + timedelta(minutes=20), tmp_path)
    assert set(live) == {"deoft", "frabb"}
    assert set(read_demand(NOW + timedelta(minutes=30), tmp_path)) == {"frabb"}
    assert read_demand(NOW + timedelta(hours=2), tmp_path) == {}


class _Resp:
    def __init__(self, status=200, content=b"", text=None):
        self.status_code = status
        self.content = content
        self.text = text if text is not None else content.decode("utf-8", "replace")

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")

    def json(self):
        return json.loads(self.content)


class _FakeBucket:
    """Answers ListObjectsV2 (prefix, start-after, delimiter) and GETs."""

    base = "https://bucket.test/openradar-24h"

    def __init__(self, objects: dict[str, bytes]):
        self.objects = objects
        self.gets: list[str] = []

    def get(self, url, timeout=None):
        if "meteogate" in url:
            return _Resp(503)
        parsed = urlparse(url)
        if parsed.query:
            q = {k: v[0] for k, v in parse_qs(parsed.query, keep_blank_values=True).items()}
            prefix, after = q.get("prefix", ""), q.get("start-after", "")
            keys = sorted(k for k in self.objects if k.startswith(prefix) and k > after)
            if q.get("delimiter") == "/":
                subs = sorted({prefix + k[len(prefix):].split("/", 1)[0] + "/" for k in keys})
                body = "".join(f"<CommonPrefixes><Prefix>{s}</Prefix></CommonPrefixes>" for s in subs)
            else:
                body = "".join(f"<Contents><Key>{k}</Key><Size>{len(self.objects[k])}</Size></Contents>" for k in keys)
            xml = ('<?xml version="1.0" encoding="UTF-8"?><ListBucketResult '
                   'xmlns="http://s3.amazonaws.com/doc/2006-03-01/">' + body + "</ListBucketResult>")
            return _Resp(200, xml.encode())
        key = unquote(parsed.path.split("/openradar-24h/", 1)[1])
        self.gets.append(key)
        return _Resp(200, self.objects[key]) if key in self.objects else _Resp(404)


def test_collector_fetches_newest_dbzh_only(tmp_path, monkeypatch):
    monkeypatch.delenv("WB_RADAR_VOLUMES_SKIP", raising=False)
    day = "2026/12/13/DE/zzrad/SCAN/"
    keys = {
        day + "zzrad@20261213T2045@0.5@DBZH.h5": b"old",          # older than 20 min
        day + "zzrad@20261213T2100@0.5@DBZH.h5": b"a" * 10,
        day + "zzrad@20261213T2100@0.5@TH.h5": b"skip-th",       # no DBZH
        day + "zzrad@20261213T2100@90.0@DBZH_TH.h5": b"birdbath",  # vertical
        day + "zzrad@20261213T2105@1.5@DBZH_TH_VRADH.h5": b"b" * 20,
    }
    # zzrad's country folder is its first two letters: "ZZ".
    keys = {k.replace("/DE/", "/ZZ/"): v for k, v in keys.items()}
    bucket = _FakeBucket(keys)
    store = VolumeStore(tmp_path)
    collector = VolumeCollector(store, session=bucket, base_url=_FakeBucket.base)
    now = datetime(2026, 12, 13, 21, 9, tzinfo=timezone.utc)
    result = collector.run(now=now, demand={"zzrad": now + timedelta(minutes=10)})
    names = sorted(p.name for p in (tmp_path / "zzrad").iterdir())
    assert names == ["zzrad@20261213T2100@0.5@DBZH.h5", "zzrad@20261213T2105@1.5@DBZH_TH_VRADH.h5"]
    assert result.fetched == 2 and result.bytes_in == 30 and result.failed == 0
    # A second pass inside the list interval does nothing; after it, nothing new.
    assert collector.run(now=now + timedelta(seconds=30), demand={"zzrad": now}).listed == 0
    again = collector.run(now=now + timedelta(minutes=3), demand={"zzrad": now + timedelta(minutes=10)})
    assert again.fetched == 0 and again.listed == 1
    # Purge drops what is past retention.
    store.purge(now + timedelta(hours=1))
    assert not list((tmp_path / "zzrad").glob("*.h5"))


def test_collector_first_pass_fetches_one_pvol_not_every_cycle(tmp_path, monkeypatch):
    monkeypatch.delenv("WB_RADAR_VOLUMES_SKIP", raising=False)
    day = "2026/12/13/NL/nldhl/PVOL/"
    keys = {
        day + f"nldhl@20261213T{hhmm}@0.3_0.8_1.2@DBZH_TH.h5": hhmm.encode()
        for hhmm in ("2050", "2055", "2100", "2105")
    }
    bucket = _FakeBucket(keys)
    collector = VolumeCollector(VolumeStore(tmp_path), session=bucket, base_url=_FakeBucket.base)
    now = datetime(2026, 12, 13, 21, 9, tzinfo=timezone.utc)
    result = collector.run(now=now, demand={"nldhl": now + timedelta(minutes=10)})
    assert result.fetched == 1
    assert [p.name for p in (tmp_path / "nldhl").iterdir()] == ["nldhl@20261213T2105@0.3_0.8_1.2@DBZH_TH.h5"]


def test_collector_caches_a_missing_folder(tmp_path, monkeypatch):
    monkeypatch.delenv("WB_RADAR_VOLUMES_SKIP", raising=False)
    bucket = _FakeBucket({})
    listings: list[str] = []
    real_get = bucket.get

    def counting_get(url, timeout=None):
        if "delimiter=" in url:
            listings.append(url)
        return real_get(url, timeout)

    bucket.get = counting_get
    collector = VolumeCollector(VolumeStore(tmp_path), session=bucket, base_url=_FakeBucket.base)
    now = datetime(2026, 12, 13, 21, 9, tzinfo=timezone.utc)
    demand = {"zznon": now + timedelta(hours=1)}
    collector.run(now=now, demand=demand)
    first = len(listings)
    assert first >= 1
    collector.run(now=now + timedelta(minutes=5), demand=demand)
    assert len(listings) == first
    collector.run(now=now + timedelta(minutes=16), demand=demand)
    assert len(listings) > first


def test_read_demand_treats_naive_expiry_as_utc(tmp_path):
    (tmp_path / "demand.json").write_text(json.dumps({"deoft": "2026-12-13T21:30:00"}))
    assert set(read_demand(datetime(2026, 12, 13, 21, 0, tzinfo=timezone.utc), tmp_path)) == {"deoft"}


def test_collector_honours_skip_list(tmp_path, monkeypatch):
    monkeypatch.setenv("WB_RADAR_VOLUMES_SKIP", "nldhl")
    bucket = _FakeBucket({"2026/12/13/NL/nldhl/PVOL/nldhl@20261213T2100@0.3@DBZH_TH.h5": b"x"})
    collector = VolumeCollector(VolumeStore(tmp_path), session=bucket, base_url=_FakeBucket.base)
    result = collector.run(now=NOW, demand={"nldhl": NOW + timedelta(minutes=5)})
    assert result.radars == 0 and bucket.gets == []


def _decode(runs):
    out = []
    for code, count in runs:
        out.extend([code] * count)
    return out


def test_live_tick_notes_demand_for_live_routes(tmp_path, monkeypatch):
    from weatherbrief.tasks import live_tick

    monkeypatch.setenv("WB_OBSERVED_ENABLED", "1")
    monkeypatch.setenv("WB_RADAR_VOLUMES", "1")
    monkeypatch.setattr("weatherbrief.observed.volumes.volumes_root", lambda *a: tmp_path)
    monkeypatch.setattr("weatherbrief.observed.radar_sites.volumes_root", lambda *a: tmp_path)
    route = RouteConfig(name="ZZ uk", waypoints=[
        Waypoint(icao="EGTR", name="Elstree", lat=51.655, lon=-0.326),
        Waypoint(icao="LFAT", name="Le Touquet", lat=50.517, lon=1.627),
    ])
    live_tick._note_radar_demand([route])
    assert set(read_demand(root=tmp_path)) == {"frabb", "bejab"}
    monkeypatch.setenv("WB_RADAR_VOLUMES", "0")
    (tmp_path / "demand.json").unlink()
    live_tick._note_radar_demand([route])
    assert not (tmp_path / "demand.json").exists()
