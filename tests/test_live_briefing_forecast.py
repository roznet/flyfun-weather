"""Radar storms against the briefing's convective forecast (#792, §110).

A storm inside a model's Convective ribbon band (AMBER/RED within ±10 NM)
stays a ``worse`` row with its tier and alerts, but the glance headline, the
highlight facts and the agent block read it as "as briefed".
"""

from __future__ import annotations

import json
from datetime import timedelta

from test_live_storms import DEP, ROUTE, cell, frame, rows, storms_at

from weatherbrief.analysis.forecast_compare import (
    ForecastAt,
    as_briefed_words,
    combine,
    forecast_at,
)
from weatherbrief.models.live import BriefingForecast, LiveChange, LiveChanges
from weatherbrief.observed.storms import CellFrames
from weatherbrief.tasks import live_highlight as lh
from weatherbrief.tasks.live_glance import _headline
from weatherbrief.tasks.live_significance import briefed_storm_row, mark_briefing_forecast

NOW = DEP + timedelta(minutes=10)


def lane(**per_model):
    """A forecast lane with one convective advisory; ``per_model`` maps a model
    to its ribbon bands ``[from, to, severity]``."""
    return {
        "v": 1, "route_nm": 154.0, "models": list(per_model),
        "advisories": [
            {"advisory_id": "icing", "per_model": [{"model": "gfs", "ribbon": [[0, 154, "red"]]}]},
            {"advisory_id": "convective", "aggregate_status": "amber", "per_model": [
                {"model": m, "status": "amber", "ribbon": bands} for m, bands in per_model.items()
            ]},
        ],
    }


# --- Pure rules --------------------------------------------------------------


def test_band_within_ten_nm_counts_and_a_farther_one_does_not():
    ln = lane(gfs=[[0, 40, "green"], [40, 70, "amber"], [70, 154, "green"]],
              ecmwf=[[0, 154, "green"]])
    near = forecast_at(ln, 78.0)  # 8 NM past the band's end
    assert near == ForecastAt(models=("gfs",), graded=("gfs", "ecmwf"))
    far = forecast_at(ln, 85.0)
    assert far is not None and far.models == () and not far.forecast


def test_unknown_without_lane_advisory_or_grading():
    assert forecast_at(None, 50.0) is None
    assert forecast_at({"advisories": []}, 50.0) is None
    # A model with no sounding there is neither for nor against.
    assert forecast_at(lane(gfs=[[0, 154, "unavailable"]]), 50.0) is None


def test_majority_words_and_minority_names_the_models():
    assert as_briefed_words(ForecastAt(("gfs", "icon"), ("gfs", "icon", "ecmwf"))) == "as briefed"
    assert as_briefed_words(ForecastAt(("gfs",), ("gfs", "icon", "ecmwf"))) == "as briefed by GFS"
    assert as_briefed_words(ForecastAt(("gfs", "ukmo"), ("gfs", "ukmo", "ecmwf", "icon"))) \
        == "as briefed by GFS and UKV"
    assert as_briefed_words(ForecastAt((), ("gfs",))) is None
    assert as_briefed_words(None) is None


def test_a_cluster_is_forecast_only_when_every_storm_was():
    a = ForecastAt(("gfs", "icon"), ("gfs", "icon", "ecmwf"))
    b = ForecastAt(("gfs",), ("gfs", "icon", "ecmwf"))
    assert combine([a, b]) == ForecastAt(("gfs",), ("ecmwf", "gfs", "icon"))
    assert combine([a, ForecastAt((), ("gfs",))]).forecast is False
    # GFS had one storm, ICON the other: no model had the cluster.
    split = combine([ForecastAt(("gfs",), ("gfs", "icon")), ForecastAt(("icon",), ("gfs", "icon"))])
    assert split == ForecastAt((), ("gfs", "icon")) and not split.forecast
    assert combine([a, None]) is None
    assert combine([]) is None


# --- Storm rows --------------------------------------------------------------


def _storms(lane_doc, *cells):
    st = storms_at(NOW, list(cells))
    mark_briefing_forecast(st, lane_doc)
    return st


def test_storm_inside_the_band_stays_a_worse_row_marked_as_briefed():
    st = _storms(lane(gfs=[[0, 50, "amber"], [50, 154, "green"]], icon=[[0, 154, "amber"]],
                      ecmwf=[[0, 154, "green"]]),
                 cell("core41-a", along=45, cross=2, flashes=3))
    (row,) = rows(st, now=NOW)
    assert row.kind == "storm" and row.direction == "worse"
    assert row.tier == "alert"  # alerts unchanged (§41)
    assert row.briefing_forecast.models == ["gfs", "icon"]
    assert row.message.endswith(" · as briefed")
    assert briefed_storm_row(row)


def test_storm_outside_every_band_is_not_briefed():
    st = _storms(lane(gfs=[[0, 154, "green"]]), cell("core41-a", along=60, cross=2))
    (row,) = rows(st, now=NOW)
    assert row.briefing_forecast is not None and row.briefing_forecast.models == []
    assert " · as briefed" not in row.message
    assert not briefed_storm_row(row)


def test_no_lane_leaves_storms_unknown():
    st = _storms(None, cell("core41-a", along=60, cross=2))
    assert st.storms[0].briefing_forecast is None
    (row,) = rows(st, now=NOW)
    assert row.briefing_forecast is None and not briefed_storm_row(row)


# --- Glance headline ---------------------------------------------------------


def _row(key, *, role="route", kind="storm", bf=None, direction="worse"):
    return LiveChange(key=key, kind=kind, source="RADAR" if kind == "storm" else "METAR",
                      direction=direction, tier="highlight", role=role, message="m", briefing_forecast=bf)


AS_BRIEFED = BriefingForecast(models=["gfs", "icon"], graded=["gfs", "icon", "ecmwf"], words="as briefed")
BY_GFS = BriefingForecast(models=["gfs"], graded=["gfs", "icon", "ecmwf"], words="as briefed by GFS")
NOT = BriefingForecast(models=[], graded=["gfs"], words=None)


def _head(*changes, source="briefing"):
    return _headline(LiveChanges(computed_at=NOW, baseline_source=source, changes=list(changes)), NOW)


def test_briefed_storms_alone_read_as_briefed():
    assert _head(_row("storm:a", bf=AS_BRIEFED)) == ("Observed 12:10Z · cells en route as briefed", "as_briefed")
    assert _head(_row("storm:a", bf=BY_GFS)) == (
        "Observed 12:10Z · cells en route as briefed by GFS", "as_briefed")


def test_unbriefed_storm_and_airport_still_count_as_worse():
    text, comparison = _head(_row("storm:a", bf=AS_BRIEFED), _row("storm:b", bf=NOT),
                             _row("metar:ZZDS", role="destination", kind="metar_category"))
    assert text == ("Observed 12:10Z · 2 worse since the briefing (en route, arrival), "
                    "cells en route as briefed")
    assert comparison == "worse"


def test_headline_count_is_the_pill_count_less_the_briefed_storms():
    rows_ = [_row("storm:a", bf=AS_BRIEFED), _row("storm:b", bf=NOT), _row("metar:X", kind="metar_category")]
    changes = LiveChanges(computed_at=NOW, changes=rows_)
    assert (changes.worsened_count, changes.briefed_storms) == (3, [rows_[0]])
    assert "2 worse since the briefing" in _headline(changes, NOW)[0]
    assert "briefed_storms" not in changes.model_dump()


def test_unknown_storm_is_worse_as_before():
    assert _head(_row("storm:a")) == ("Observed 12:10Z · 1 worse since the briefing (en route)", "worse")


def test_mixed_minority_wordings_say_some_models():
    text, _ = _head(_row("storm:a", bf=BY_GFS),
                    _row("storm:b", bf=BriefingForecast(models=["icon"], graded=["gfs", "icon", "ecmwf"],
                                                        words="as briefed by ICON")))
    assert text == "Observed 12:10Z · cells en route as briefed by some models"


def test_live_start_baseline_counts_storms_as_before():
    # From live start a storm is a change since tracking began, forecast or not.
    text, comparison = _head(_row("storm:a", bf=AS_BRIEFED), source="live_start")
    assert text == "Observed 12:10Z · 1 worse since live tracking began (en route)"
    assert comparison == "worse"


# --- Highlight facts ---------------------------------------------------------


def _cells_facts(*bfs):
    storms = [{"id": f"s{i}", "ahead": True, "peak_dbz": 44, "along_nm": 100 + i, "offtrack_nm": 3,
               "relative_motion": "parallel", "trend": "steady",
               **({"briefing_forecast": b.model_dump()} if b is not None else {})}
              for i, b in enumerate(bfs)]
    return lh._cells_ahead({"status": "available", "corridor_nm": 30, "storms": storms})


def test_highlight_facts_say_whether_cells_were_briefed():
    assert _cells_facts(AS_BRIEFED, AS_BRIEFED)["vs_briefing"].startswith("as briefed:")
    assert _cells_facts(BY_GFS)["vs_briefing"] == "as briefed by GFS only: the other models did not forecast them"
    assert _cells_facts(NOT)["vs_briefing"] == "not in the briefing's convective forecast"
    assert _cells_facts(AS_BRIEFED, NOT)["vs_briefing"] == "some inside the briefing's convective forecast, some not"
    assert "vs_briefing" not in _cells_facts(None)
    # An unknown cell is never "not forecast", and blocks "all inside".
    assert "vs_briefing" not in _cells_facts(AS_BRIEFED, None)
    assert "vs_briefing" not in _cells_facts(NOT, None)


def test_as_briefed_in_text_without_the_facts_is_flagged():
    facts = {"cells_ahead": _cells_facts(NOT)}
    assert "says as briefed without it in the facts" in lh.review_flags("Cells ahead, as briefed.", facts)
    # The words elsewhere in the facts do not grant it.
    elsewhere = {"cells_ahead": "none within 30 NM", "nutshell": "TAF as briefed"}
    assert "says as briefed without it in the facts" in lh.review_flags("Cells ahead, as briefed.", elsewhere)
    ok = {"cells_ahead": _cells_facts(AS_BRIEFED)}
    assert not any("as briefed" in f for f in lh.review_flags("Cells ahead, as briefed.", ok))


# --- One tick, end to end ----------------------------------------------------


def test_commit_reads_the_pack_lane_and_marks_the_storm(tmp_path):
    from weatherbrief.tasks.live_layer import commit_live_update, summarize_live

    pack = tmp_path / "user" / "flight-zz" / "2026-10-06T10-00-00"
    pack.mkdir(parents=True)
    (pack / "forecast_lane.json").write_text(json.dumps(lane(gfs=[[0, 154, "amber"]], icon=[[0, 154, "amber"]])))
    briefing = {"route": ROUTE.model_dump(mode="json"), "departure_time": DEP.isoformat()}
    layer = commit_live_update(
        pack, briefing_data=briefing, observations=None, sigmets=None, observed=None,
        started_at=NOW, now=NOW,
        cells=CellFrames("available", newest=frame(NOW - timedelta(minutes=5), [
            cell("core41-a", along=60, cross=2)])),
    )
    assert layer.storms.storms[0].briefing_forecast.words == "as briefed"
    storm_rows = [c for c in layer.changes.changes if c.kind == "storm"]
    assert storm_rows and all(briefed_storm_row(c) for c in storm_rows)
    assert "as briefed" in layer.glance.headline and "worse" not in layer.glance.headline
    block = summarize_live(layer, briefing)
    assert any(c.get("briefing_forecast") == "as briefed" for c in block["changes"])
