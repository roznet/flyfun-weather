"""ifr_feasibility folds each end's IFR availability into its grade (#863).

Owner decisions on #863: ``worst(weather, availability)`` per end, no cap; the
IFR card prints its own short clause; a data gap leaves the weather grade; the
GB departure exemption carries over; a switched-off sibling card still feeds
the composite with catalog defaults. The availability grade is the sibling
cards' own per-model function, so the cards cannot disagree.
"""

from __future__ import annotations

import pytest

from weatherbrief.analysis.advisories import RouteContext, evaluate_all
from weatherbrief.analysis.advisories.approach_feasibility import (
    ApproachFeasibilityEvaluator,
    resolve_approach_params,
)
from weatherbrief.analysis.advisories.departure_feasibility import (
    DepartureFeasibilityEvaluator,
)
from weatherbrief.analysis.advisories.ifr_feasibility import _check_airport_ifr
from weatherbrief.models import AdvisoryStatus
from weatherbrief.models.airport_conditions import (
    AirportApproaches,
    AirportConditions,
    AirportConditionsSummary,
    AirportModelCondition,
    FlightCategory,
    RunwayApproach,
)

MODELS = ["ecmwf", "gfs"]
_ILS_25 = RunwayApproach(name="RWY25 ILS", approach_type="ILS", runway_id="25")


def _cond(model: str, cat: FlightCategory, ceiling: float | None) -> AirportModelCondition:
    return AirportModelCondition(model=model, flight_category=cat, ceiling_ft=ceiling)


def _conditions(
    dep_cat: FlightCategory = FlightCategory.VFR,
    arr_cat: FlightCategory = FlightCategory.VFR,
    dep_ceiling: float | None = None,
    arr_ceiling: float | None = None,
) -> AirportConditions:
    dep = AirportConditionsSummary(icao="ZZDA", name="ZZDA", conditions=[
        _cond(m, dep_cat, dep_ceiling) for m in MODELS
    ])
    arr = AirportConditionsSummary(icao="ZZAA", name="ZZAA", conditions=[
        _cond(m, arr_cat, arr_ceiling) for m in MODELS
    ])
    return AirportConditions(departure=dep, arrival=arr)


def _approaches(
    icao: str, *approaches: RunwayApproach, iso_country: str | None = "CH",
    lookup_failed: bool = False, has_procedure_data: bool | None = None,
) -> AirportApproaches:
    return AirportApproaches(
        icao=icao,
        has_procedure_data=(
            bool(approaches) if has_procedure_data is None else has_procedure_data
        ),
        iso_country=iso_country,
        lookup_failed=lookup_failed, approaches=list(approaches),
    )


def _ctx(conditions, dep=None, arr=None, advisory_params=None) -> RouteContext:
    return RouteContext(
        analyses=[], cross_sections=[], elevation=None, models=MODELS,
        cruise_altitude_ft=8000, flight_ceiling_ft=12000, total_distance_nm=150,
        airport_conditions=conditions, departure_approaches=dep,
        arrival_approaches=arr, advisory_params=advisory_params or {},
    )


def _ends(ctx: RouteContext):
    """(dep_status, arr_status, detail, clauses) for the first model."""
    _status, detail, dep, arr, clauses = _check_airport_ifr(
        ctx, MODELS[0], 200, 400, resolve_approach_params(ctx),
    )
    return dep, arr, detail, clauses


class TestDeparture:
    def test_lszf_like_mvfr_without_procedures_is_amber(self):
        """The #829/#863 case: CH field, no procedures, MVFR departure."""
        ctx = _ctx(_conditions(dep_cat=FlightCategory.MVFR, dep_ceiling=1500),
                   dep=_approaches("ZZDA"))
        dep, arr, detail, clauses = _ends(ctx)
        assert dep == AdvisoryStatus.AMBER
        assert arr == AdvisoryStatus.GREEN
        assert detail == "Dep ZZDA MVFR — no published IFR procedures"
        # Printed as an AirportClause so the aggregate swaps in the consensus.
        dep_clause = next(c for c in clauses if c.end == "dep")
        assert dep_clause.printed and dep_clause.text == detail

    def test_matches_departure_card_per_model(self):
        ctx = _ctx(_conditions(dep_cat=FlightCategory.IFR, dep_ceiling=800),
                   dep=_approaches("ZZDA"))
        sibling = DepartureFeasibilityEvaluator.evaluate(ctx, {})
        for m in sibling.per_model:
            _s, _d, dep, _a, _c = _check_airport_ifr(
                ctx, m.model, 200, 400, resolve_approach_params(ctx),
            )
            assert dep == m.status

    def test_field_with_ils_unchanged(self):
        base = _ctx(_conditions(dep_cat=FlightCategory.IFR, dep_ceiling=800))
        with_ils = _ctx(_conditions(dep_cat=FlightCategory.IFR, dep_ceiling=800),
                        dep=_approaches("ZZDA", _ILS_25))
        assert _ends(base)[:3] == _ends(with_ils)[:3]
        assert _ends(with_ils)[0] == AdvisoryStatus.GREEN

    def test_vfr_departure_unchanged(self):
        dep, _arr, detail, _c = _ends(_ctx(_conditions(), dep=_approaches("ZZDA")))
        assert dep == AdvisoryStatus.GREEN
        assert detail == ""

    def test_gb_exemption_carries_over(self):
        ctx = _ctx(_conditions(dep_cat=FlightCategory.IFR, dep_ceiling=800),
                   dep=_approaches("ZZDA", iso_country="GB"))
        dep, _arr, detail, _c = _ends(ctx)
        assert dep == AdvisoryStatus.GREEN
        assert detail == ""

    def test_lifr_below_min_keeps_red_and_adds_clause(self):
        ctx = _ctx(_conditions(dep_cat=FlightCategory.LIFR, dep_ceiling=100),
                   dep=_approaches("ZZDA"))
        dep, _arr, detail, _c = _ends(ctx)
        assert dep == AdvisoryStatus.RED
        assert detail.startswith("Dep ZZDA LIFR ceiling 100ft < 200ft min")
        assert detail.endswith("— no published IFR procedures")


class TestArrival:
    @pytest.mark.parametrize("has_rows, text", [
        (True, "No published instrument approach at ZZAA"),
        # Zero procedure rows in a surveyed country is a genuine absence too
        # (AirportApproaches docstring); only lookup_failed is a data gap.
        (False, "No approach procedure data for ZZAA"),
    ])
    def test_no_iap_at_ifr_is_red(self, has_rows, text):
        ctx = _ctx(_conditions(arr_cat=FlightCategory.IFR, arr_ceiling=800),
                   arr=_approaches("ZZAA", has_procedure_data=has_rows))
        _dep, arr, detail, _c = _ends(ctx)
        assert arr == AdvisoryStatus.RED
        assert detail == f"Arr ZZAA IFR — {text}"

    def test_lifr_below_both_minima_prints_both_ceilings(self):
        """Known and accepted: the pilot's own minimum, then the plate's. A
        later trim should be deliberate."""
        ctx = _ctx(_conditions(arr_cat=FlightCategory.LIFR, arr_ceiling=100),
                   arr=_approaches("ZZAA", _ILS_25))
        _dep, arr, detail, _c = _ends(ctx)
        assert arr == AdvisoryStatus.RED
        assert detail.startswith("Arr ZZAA LIFR ceiling 100ft < 400ft min — ")
        assert detail.count("100ft") == 2

    def test_matches_approach_card_per_model(self):
        ctx = _ctx(_conditions(arr_cat=FlightCategory.MVFR, arr_ceiling=2000),
                   arr=_approaches("ZZAA"))
        sibling = ApproachFeasibilityEvaluator.evaluate(
            ctx, resolve_approach_params(ctx),
        )
        for m in sibling.per_model:
            _s, _d, _dep, arr, _c = _check_airport_ifr(
                ctx, m.model, 200, 400, resolve_approach_params(ctx),
            )
            assert arr == m.status == AdvisoryStatus.AMBER

    def test_vfr_arrival_unchanged(self):
        _dep, arr, detail, _c = _ends(_ctx(_conditions(), arr=_approaches("ZZAA")))
        assert arr == AdvisoryStatus.GREEN
        assert detail == ""


class TestDataGaps:
    @pytest.mark.parametrize("approaches", [
        None, _approaches("ZZDA", lookup_failed=True),
    ])
    def test_gap_leaves_weather_grade_and_prints_nothing(self, approaches):
        weather_only = _ctx(_conditions(FlightCategory.IFR, FlightCategory.IFR, 800, 800))
        gap = _ctx(
            _conditions(FlightCategory.IFR, FlightCategory.IFR, 800, 800),
            dep=approaches,
            arr=None if approaches is None else _approaches("ZZAA", lookup_failed=True),
        )
        assert _ends(gap)[:3] == _ends(weather_only)[:3]
        assert _ends(gap)[0] == AdvisoryStatus.GREEN


class TestSwitchedOffSiblings:
    def test_siblings_off_still_fold(self):
        """Owner decision on #863: the switch decides what shows, not what IFR knows."""
        ctx = _ctx(_conditions(dep_cat=FlightCategory.MVFR, dep_ceiling=1500),
                   dep=_approaches("ZZDA"))
        results = evaluate_all(ctx, enabled_ids={"ifr_feasibility"})
        assert [r.advisory_id for r in results] == ["ifr_feasibility"]
        dep, *_ = _ends(ctx)
        assert dep == AdvisoryStatus.AMBER

    def test_approach_params_defaults_when_card_off(self):
        defaults = {p.key: p.default
                    for p in ApproachFeasibilityEvaluator.catalog_entry().parameters}
        assert resolve_approach_params(_ctx(_conditions())) == defaults
        tuned = _ctx(_conditions(), advisory_params={
            "approach_feasibility": {"tailwind_limit_kt": 5},
        })
        assert resolve_approach_params(tuned)["tailwind_limit_kt"] == 5


class TestAltitudeTable:
    def test_rows_carry_departure_availability(self):
        """The altitude table builds its own context: it must pass the lookups,
        or its IFR row disagrees with the card at the filed level."""
        from weatherbrief.analysis.advisories.altitude_table import compute_altitude_table

        kwargs = dict(
            analyses=[], cross_sections=[], elevation=None, models=MODELS,
            cruise_altitude_ft=6000, flight_ceiling_ft=8000, total_distance_nm=150,
            airport_conditions=_conditions(dep_cat=FlightCategory.MVFR, dep_ceiling=1500),
            enabled_ids={"ifr_feasibility"},
        )
        with_lookup = compute_altitude_table(
            **kwargs, departure_approaches=_approaches("ZZDA"),
        )
        without = compute_altitude_table(**kwargs)
        assert with_lookup.rows
        for row in with_lookup.rows:
            assert row.statuses["ifr_feasibility"] == AdvisoryStatus.AMBER
        for row in without.rows:
            assert row.statuses["ifr_feasibility"] != AdvisoryStatus.AMBER


class TestRerunPassesNavDb:
    """The corpus replay must see procedures, or #863 replays as no change."""

    def test_rerun_manifest_passes_airports_db(self, tmp_path, monkeypatch):
        from types import SimpleNamespace

        from weatherbrief.eval_workbench import rerun
        import weatherbrief.tasks.advise as advise

        (tmp_path / "route_analyses.json").write_text("{}")
        (tmp_path / "cross_section.json").write_text("[]")
        seen = {}

        def fake(pack_dir, **kwargs):
            seen.update(kwargs)
            return SimpleNamespace(manifest=object(), error=None)

        monkeypatch.setattr(advise, "run_advisories_from_pack", fake)
        monkeypatch.setenv("AIRPORTS_DB", "/zz/nav.db")
        rerun.rerun_manifest(tmp_path, None)
        assert seen["airports_db_path"] == "/zz/nav.db"

        monkeypatch.delenv("AIRPORTS_DB")
        rerun.rerun_manifest(tmp_path, None)
        assert seen["airports_db_path"] is None

    def test_rerun_manifest_supplies_airport_conditions(self, tmp_path, monkeypatch):
        """Without conditions the lookups have no category to grade against."""
        import json
        from types import SimpleNamespace

        from weatherbrief.eval_workbench import rerun
        import weatherbrief.tasks.advise as advise

        (tmp_path / "route_analyses.json").write_text("{}")
        (tmp_path / "cross_section.json").write_text("[]")
        seen = {}

        def fake(pack_dir, **kwargs):
            seen.update(kwargs)
            return SimpleNamespace(manifest=object(), error=None)

        monkeypatch.setattr(advise, "run_advisories_from_pack", fake)
        monkeypatch.setattr(advise, "_compute_airport_conditions", lambda *a: a)
        monkeypatch.setenv("AIRPORTS_DB", "/zz/nav.db")

        # No briefing.json: conditions stay a gap, as before.
        rerun.rerun_manifest(tmp_path, None)
        assert seen["airport_conditions_recompute"] is None

        (tmp_path / "briefing.json").write_text(json.dumps({"route": {
            "name": "t", "waypoints": [
                {"icao": "ZZDA", "name": "ZZDA", "lat": 47.0, "lon": 8.0},
                {"icao": "ZZAA", "name": "ZZAA", "lat": 48.0, "lon": 9.0},
            ],
        }}))
        rerun.rerun_manifest(tmp_path, None)
        analyses, sections, models, route, db = seen["airport_conditions_recompute"](
            ["a"], ["cs"], ["gfs"],
        )
        assert (analyses, sections, models, db) == (["a"], ["cs"], ["gfs"], "/zz/nav.db")
        assert (route.origin.icao, route.destination.icao) == ("ZZDA", "ZZAA")
