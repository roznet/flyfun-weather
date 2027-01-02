"""The refresh gate has exactly one entry point (issue #558).

``decide_refresh`` answers a question purely about *model runs*; it is blind to
the flight's own parameters having changed. ``apply_params_change_override``
supplies that half, and for a while it was opt-in at six separate call sites —
three of which only became correct via follow-up commits after the fact. A
missed site fails silently: the pilot is shown a briefing computed for their
previous departure time, labelled up to date, with nothing raising an error.

``gated_data_status`` is now the single boundary, and the guard test below is
what stops a seventh caller from reintroducing the gap.
"""

import ast
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import pytest

SRC_ROOT = Path(__file__).resolve().parents[1] / "src"

# Callable directly only from the module that owns the boundary.
GUARDED = {
    "decide_refresh", "apply_params_change_override", "apply_aircraft_change_override",
    "apply_gramet_override",
}
BOUNDARY_MODULE = SRC_ROOT / "weatherbrief" / "api" / "packs.py"


def _called_names(tree):
    """Every function name invoked in *tree* (bare and attribute calls alike)."""
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if isinstance(func, ast.Name):
            yield func.id, node.lineno
        elif isinstance(func, ast.Attribute):
            yield func.attr, node.lineno


class TestGateHasOneEntryPoint:
    def test_no_production_code_calls_the_gate_halves_directly(self):
        """Only ``api/packs.py`` may call the two halves of the gate.

        Everything else goes through ``gated_data_status``, which applies both.
        Calling ``decide_refresh`` alone compiles, reads as complete and passes
        its own tests — the bug only appears when a pilot edits a flight and
        that one surface reports stale data as current. AST-based so comments
        and docstrings mentioning the names don't trip it.
        """
        offenders = []
        for path in SRC_ROOT.rglob("*.py"):
            if path == BOUNDARY_MODULE:
                continue
            tree = ast.parse(path.read_text(), filename=str(path))
            for name, lineno in _called_names(tree):
                if name in GUARDED:
                    rel = path.relative_to(SRC_ROOT)
                    offenders.append(f"{rel}:{lineno} calls {name}()")

        assert not offenders, (
            "The refresh gate must be reached through "
            "weatherbrief.api.packs.gated_data_status(), which applies the "
            "params-change override (#552/#558). Calling these directly "
            "reintroduces the silent stale-briefing bug:\n  "
            + "\n  ".join(offenders)
        )

    def test_boundary_is_exported_where_the_callers_import_it_from(self):
        from weatherbrief.api.packs import gated_data_status

        assert callable(gated_data_status)


def _ms(state, covers=True, next_expected="2026-05-20T12:00:00+00:00"):
    from weatherbrief.api.packs import ModelStatus

    return ModelStatus(
        source="m:openmeteo", pack_init=1, latest_available=2,
        next_expected=next_expected, state=state, covers_horizon=covers,
    )


def _status(*models):
    """DataStatus from (state, covers) tuples — mirrors test_packs.py's helper."""
    from weatherbrief.api.packs import DataStatus

    out = {f"m{i}": _ms(s, c) for i, (s, c) in enumerate(models)}
    stale = [m for m, ms in out.items() if ms.state == "stale"]
    return DataStatus(fresh=not stale, stale_models=stale, models=out)


DEPARTURE = datetime(2026, 5, 25, 9, 0, tzinfo=timezone.utc)


def _flight():
    from weatherbrief.models import Flight

    return Flight(
        id="f1", user_id="u", route_name="EGTF-LFAT",
        waypoints=["EGTF", "LFAT"],
        departure_time=DEPARTURE,
        cruise_altitude_ft=8000, flight_duration_hours=2.0,
        created_at=datetime(2026, 5, 20, tzinfo=timezone.utc),
    )


def _pack(flight, params_hash):
    from weatherbrief.models import BriefingPackMeta

    return BriefingPackMeta(
        flight_id=flight.id,
        fetch_timestamp=datetime(2026, 5, 20, 20, 0, tzinfo=timezone.utc),
        days_out=5,
        model_init_times={}, grib_init_times={}, model_sources={},
        flight_params_hash=params_hash,
    )


@pytest.fixture
def quiet_models():
    """No covering model has moved — the bare gate answers "none" at D-5."""
    with patch(
        "weatherbrief.api.packs._build_data_status",
        return_value=_status(("current", True), ("current", True), ("current", True)),
    ) as m:
        yield m


class TestGatedDataStatus:
    """The behaviour the six call sites now inherit instead of re-deriving."""

    def test_params_change_forces_full_when_no_model_moved(self, quiet_models):
        """The #552 scenario: pilot edits departure, no new run exists.

        Bare gate says "none" and the caller would hand back the pre-edit pack
        as complete. The boundary must upgrade it to "full".
        """
        from weatherbrief.api.packs import gated_data_status

        flight = _flight()
        status = gated_data_status(
            _pack(flight, "stamped-for-the-old-departure"),
            flight,
            now=datetime(2026, 5, 20, 8, 0, tzinfo=timezone.utc),  # D-5
        )

        assert status.refresh_decision.mode == "full"
        assert "parameters changed" in status.refresh_decision.reason
        # A "full" decision that still lists a model wait is self-contradictory.
        assert status.refresh_decision.pending_models == []
        assert status.refresh_decision.eta_useful is None

    def test_unchanged_params_leave_the_model_decision_alone(self, quiet_models):
        """No spurious full refresh when the flight hasn't been touched."""
        from weatherbrief.api.packs import gated_data_status
        from weatherbrief.storage.flights import compute_flight_params_hash

        flight = _flight()
        status = gated_data_status(
            _pack(flight, compute_flight_params_hash(flight)),
            flight,
            now=datetime(2026, 5, 20, 8, 0, tzinfo=timezone.utc),
        )

        assert status.refresh_decision.mode == "none"

    def test_legacy_pack_without_a_stamp_is_left_alone(self, quiet_models):
        """Pre-migration-088 packs must not each force one full refresh."""
        from weatherbrief.api.packs import gated_data_status

        flight = _flight()
        status = gated_data_status(
            _pack(flight, None), flight,
            now=datetime(2026, 5, 20, 8, 0, tzinfo=timezone.utc),
        )

        assert status.refresh_decision.mode == "none"

    def test_params_override_false_is_the_schedulers_deliberate_opt_out(
        self, quiet_models
    ):
        """The routine scheduler cycle skips the override on purpose.

        An edit there is already followed by a client-driven refresh, so forcing
        a full run per edited flight would only buy a second one.
        """
        from weatherbrief.api.packs import gated_data_status

        flight = _flight()
        status = gated_data_status(
            _pack(flight, "stamped-for-the-old-departure"),
            flight,
            now=datetime(2026, 5, 20, 8, 0, tzinfo=timezone.utc),
            params_override=False,
        )

        assert status.refresh_decision.mode == "none"

    def test_now_is_threaded_into_the_lead_time(self, quiet_models):
        """The resume path passes its own clock; it must reach ``_days_out_now``.

        Same flight and same (quiet) models: at D-5 the gate is a no-op, on the
        day of departure it still owes the pilot fresh METAR/TAF.
        """
        from weatherbrief.api.packs import gated_data_status

        flight = _flight()
        pack = _pack(flight, None)  # unstamped, so only the clock is in play

        far = gated_data_status(
            pack, flight, now=DEPARTURE - timedelta(days=5),
        ).refresh_decision
        day_of = gated_data_status(
            pack, flight, now=DEPARTURE - timedelta(hours=3),
        ).refresh_decision

        assert far.days_out == 5
        assert far.mode == "none"
        assert day_of.days_out == 0
        assert day_of.mode == "realtime"

    def test_decision_is_attached_to_the_returned_status(self, quiet_models):
        """Callers read ``.refresh_decision``; it must never come back None."""
        from weatherbrief.api.packs import gated_data_status

        flight = _flight()
        status = gated_data_status(_pack(flight, None), flight)

        assert status.refresh_decision is not None
        assert status.models  # the per-model detail survives the wrapping


class TestAgentFreshnessDict:
    """``api/agent.py::_freshness_dict`` — the connector's copy of ``/packs/freshness``.

    Item 3 of #558: this helper mirrors two endpoints that are covered, but had
    no test of its own, so it could drift back off the boundary silently. The
    AST guard above only proves it doesn't call the *halves* directly — nothing
    proved it calls ``gated_data_status`` at all, and a helper that returned a
    bare ``decide_refresh`` status would still pass it.
    """

    @staticmethod
    def _flight():
        """A flight departing in the future.

        ``_freshness_dict`` takes no ``now`` — it is a live HTTP path — so the
        module-level ``_flight()`` (a fixed 2026-05-25 departure) would read as
        day-of and answer "realtime" once that date passes.
        """
        from weatherbrief.models import Flight

        return Flight(
            id="egtf_lfat-future", user_id="user-1", route_name="egtf_lfat",
            waypoints=["EGTF", "LFAT"],
            departure_time=datetime.now(timezone.utc) + timedelta(days=5),
            cruise_altitude_ft=8000, flight_duration_hours=2.0,
            created_at=datetime(2026, 5, 20, tzinfo=timezone.utc),
        )

    def _patched_agent(self, flight, packs):
        """Pin the two lookups ``_freshness_dict`` does before the gate."""
        return (
            patch("weatherbrief.api.agent.flights_api._load_flight_or_404",
                  return_value=flight),
            patch("weatherbrief.api.agent.packs_api.list_packs", return_value=packs),
        )

    def test_an_edited_flight_reads_as_needing_a_full_refresh(self, quiet_models):
        """The #552 scenario, seen through the connector.

        No covering model has moved, so the bare gate says "none" and the agent
        would tell the pilot their briefing is current — for a departure time
        they have since changed.
        """
        from weatherbrief.api.agent import _freshness_dict

        flight = self._flight()
        pack = _pack(flight, "stamped-for-the-old-departure")
        load, packs = self._patched_agent(flight, [pack])
        with load, packs:
            result = _freshness_dict(object(), "user-1", flight.id)

        assert result["refresh_decision"]["mode"] == "full"
        assert "parameters changed" in result["refresh_decision"]["reason"]

    def test_an_untouched_flight_is_left_alone(self, quiet_models):
        from weatherbrief.api.agent import _freshness_dict
        from weatherbrief.storage.flights import compute_flight_params_hash

        flight = self._flight()
        pack = _pack(flight, compute_flight_params_hash(flight))
        load, packs = self._patched_agent(flight, [pack])
        with load, packs:
            result = _freshness_dict(object(), "user-1", flight.id)

        assert result["fresh"] is True
        assert result["refresh_decision"]["mode"] == "none"

    def test_a_flight_with_no_packs_is_not_fresh(self, quiet_models):
        """Nothing to grade against — the connector must not claim "ready"."""
        from weatherbrief.api.agent import _freshness_dict

        flight = self._flight()
        load, packs = self._patched_agent(flight, [])
        with load, packs:
            result = _freshness_dict(object(), "user-1", flight.id)

        assert result == {"fresh": False}

    def test_a_throwing_gate_degrades_to_fresh_rather_than_500(self, quiet_models):
        """The documented fallback: the briefing still renders.

        ``briefing_freshness_status`` reads ``fresh`` → "ready", which is the
        deliberate choice — an unexpected gate failure must not take the whole
        agent briefing down with it.
        """
        from weatherbrief.api.agent import _freshness_dict

        flight = self._flight()
        load, packs = self._patched_agent(flight, [_pack(flight, None)])
        with load, packs, patch(
            "weatherbrief.api.packs.gated_data_status",
            side_effect=RuntimeError("gate exploded"),
        ):
            result = _freshness_dict(object(), "user-1", flight.id)

        assert result == {"fresh": True}

    def test_an_ownership_error_still_propagates(self, quiet_models):
        """Only the *gate* is caught. A 403/404 must reach the caller."""
        from fastapi import HTTPException

        from weatherbrief.api.agent import _freshness_dict

        with patch("weatherbrief.api.agent.flights_api._load_flight_or_404",
                   side_effect=HTTPException(status_code=404, detail="nope")):
            with pytest.raises(HTTPException) as exc:
                _freshness_dict(object(), "user-1", "flt-1")
        assert exc.value.status_code == 404


# --- Aircraft change (#1170) -------------------------------------------------

_D5 = datetime(2026, 5, 20, 8, 0, tzinfo=timezone.utc)


@pytest.fixture
def aircraft_db():
    """An app DB with one user, reached by the gate through ``SessionLocal``."""
    from sqlalchemy.orm import sessionmaker

    from conftest import make_app_engine
    from flyfun_common.db.models import UserPreferencesRow, UserRow

    engine = make_app_engine()
    TestSession = sessionmaker(bind=engine)
    s = TestSession()
    s.add(UserRow(id="u", provider="local", provider_sub="u", email="u@l",
                  display_name="D", approved=True))
    s.flush()
    s.add(UserPreferencesRow(user_id="u"))
    s.commit()
    s.close()
    with patch("weatherbrief.api.packs.SessionLocal", TestSession):
        yield TestSession
    engine.dispose()


def _add_aircraft(Session, **kw) -> int:
    from weatherbrief.db.models import UserAircraftRow

    s = Session()
    row = UserAircraftRow(user_id="u", **{"icao_type": "C172", **kw})
    s.add(row)
    s.commit()
    aid = row.id
    s.close()
    return aid


def _edit_aircraft(Session, aid, **kw) -> None:
    from weatherbrief.db.models import UserAircraftRow

    s = Session()
    row = s.get(UserAircraftRow, aid)
    for k, v in kw.items():
        setattr(row, k, v)
    s.commit()
    s.close()


def _stamp(Session, flight) -> str:
    """The stamp a refresh writes: what ``_prepare_refresh`` resolves and hashes."""
    from weatherbrief.api.packs import _resolve_cruise_ias_kt, _resolve_equipage
    from weatherbrief.storage.flights import compute_aircraft_params_hash

    s = Session()
    try:
        return compute_aircraft_params_hash(
            _resolve_equipage(s, flight), _resolve_cruise_ias_kt(s, flight),
        )
    finally:
        s.close()


def _stamped_pack(flight, aircraft_hash):
    from weatherbrief.storage.flights import compute_flight_params_hash

    pack = _pack(flight, compute_flight_params_hash(flight))
    pack.aircraft_params_hash = aircraft_hash
    return pack


def _decide(pack, flight, **kw):
    from weatherbrief.api.packs import gated_data_status

    return gated_data_status(pack, flight, now=kw.pop("now", _D5), **kw).refresh_decision


class TestAircraftChangeOverride:
    """Editing or switching the aircraft forces a full refresh (#1170)."""

    def _flight(self, aircraft_id=None):
        f = _flight()
        f.aircraft_id = aircraft_id
        return f

    def test_untouched_aircraft_leaves_the_model_decision_alone(
        self, quiet_models, aircraft_db,
    ):
        aid = _add_aircraft(aircraft_db, is_default=True, cruise_speed_kt=110)
        flight = self._flight(aid)
        assert _decide(_stamped_pack(flight, _stamp(aircraft_db, flight)), flight).mode == "none"

    @pytest.mark.parametrize("edit", [
        {"climb_rate_fpm": 500},
        {"climb_ias_kt": 85},
        {"descent_rate_fpm": 400},
        {"performance_preset": "hp_piston"},
        {"cruise_speed_kt": 150},
        {"ceiling_ft": 18000},
        {"is_fiki": True},
        {"icao_type": "PC12"},  # another class; C172 -> SR22 is the same SEP preset
    ])
    def test_a_performance_edit_forces_full(self, quiet_models, aircraft_db, edit):
        aid = _add_aircraft(aircraft_db, is_default=True, cruise_speed_kt=110)
        flight = self._flight(aid)
        pack = _stamped_pack(flight, _stamp(aircraft_db, flight))
        _edit_aircraft(aircraft_db, aid, **edit)

        decision = _decide(pack, flight)
        assert decision.mode == "full"
        assert "Aircraft changed" in decision.reason
        assert decision.pending_models == [] and decision.eta_useful is None

    def test_a_rename_changes_nothing(self, quiet_models, aircraft_db):
        aid = _add_aircraft(aircraft_db, is_default=True, tail_number="ZZ-OLD", nickname="Old")
        flight = self._flight(aid)
        pack = _stamped_pack(flight, _stamp(aircraft_db, flight))
        _edit_aircraft(aircraft_db, aid, tail_number="ZZ-NEW", nickname="New")
        assert _decide(pack, flight).mode == "none"

    def test_choosing_another_aircraft_forces_full(self, quiet_models, aircraft_db):
        first = _add_aircraft(aircraft_db, is_default=True, cruise_speed_kt=110)
        second = _add_aircraft(aircraft_db, icao_type="SR22", cruise_speed_kt=170)
        flight = self._flight(first)
        pack = _stamped_pack(flight, _stamp(aircraft_db, flight))
        flight.aircraft_id = second
        assert _decide(pack, flight).mode == "full"

    def test_an_identical_other_aircraft_changes_nothing(self, quiet_models, aircraft_db):
        """The hash is of what the briefing uses, not of which row it came from."""
        first = _add_aircraft(aircraft_db, is_default=True, cruise_speed_kt=110, tail_number="ZZ-AAA")
        twin = _add_aircraft(aircraft_db, cruise_speed_kt=110, tail_number="ZZ-BBB")
        flight = self._flight(first)
        pack = _stamped_pack(flight, _stamp(aircraft_db, flight))
        flight.aircraft_id = twin
        assert _decide(pack, flight).mode == "none"

    def test_new_default_reaches_a_flight_without_its_own_aircraft(
        self, quiet_models, aircraft_db,
    ):
        old = _add_aircraft(aircraft_db, is_default=True, cruise_speed_kt=110)
        flight = self._flight(None)
        pack = _stamped_pack(flight, _stamp(aircraft_db, flight))
        _edit_aircraft(aircraft_db, old, is_default=False)
        _add_aircraft(aircraft_db, icao_type="SR22", cruise_speed_kt=170, is_default=True)
        assert _decide(pack, flight).mode == "full"

    def test_fiki_profile_flag_is_not_part_of_the_stamp(self, quiet_models, aircraft_db):
        """``profile_fiki`` follows the profile: the stamp (which has it) and the
        gate's hash (which skips the profile read) must still agree."""
        import json

        from weatherbrief.db.models import FlightProfileRow

        s = aircraft_db()
        s.add(FlightProfileRow(user_id="u", name="P", is_default=True, settings_json=json.dumps(
            {"advisories": {"enabled": {"fiki_icing": True}}})))
        s.commit()
        s.close()
        aid = _add_aircraft(aircraft_db, is_default=True, is_fiki=False)
        flight = self._flight(aid)
        assert _decide(_stamped_pack(flight, _stamp(aircraft_db, flight)), flight).mode == "none"

    def test_null_stamp_is_dont_know(self, quiet_models, aircraft_db):
        aid = _add_aircraft(aircraft_db, is_default=True)
        flight = self._flight(aid)
        assert _decide(_stamped_pack(flight, None), flight).mode == "none"

    def test_routine_scheduler_cycle_skips_it(self, quiet_models, aircraft_db):
        aid = _add_aircraft(aircraft_db, is_default=True, cruise_speed_kt=110)
        flight = self._flight(aid)
        pack = _stamped_pack(flight, _stamp(aircraft_db, flight))
        _edit_aircraft(aircraft_db, aid, climb_rate_fpm=500)
        with patch("weatherbrief.api.packs.SessionLocal",
                   side_effect=AssertionError("no DB session on the routine cycle")):
            assert _decide(pack, flight, params_override=False).mode == "none"

    def test_on_the_day_it_upgrades_realtime_to_full(self, quiet_models, aircraft_db):
        aid = _add_aircraft(aircraft_db, is_default=True, cruise_speed_kt=110)
        flight = self._flight(aid)
        pack = _stamped_pack(flight, _stamp(aircraft_db, flight))
        assert _decide(pack, flight, now=DEPARTURE - timedelta(hours=3)).mode == "realtime"
        _edit_aircraft(aircraft_db, aid, cruise_speed_kt=150)
        assert _decide(pack, flight, now=DEPARTURE - timedelta(hours=3)).mode == "full"

    def test_a_failed_lookup_is_not_a_change(self, quiet_models, aircraft_db):
        aid = _add_aircraft(aircraft_db, is_default=True)
        flight = self._flight(aid)
        pack = _stamped_pack(flight, _stamp(aircraft_db, flight))
        with patch("weatherbrief.api.packs._current_aircraft_params_hash",
                   side_effect=RuntimeError("db down")):
            assert _decide(pack, flight).mode == "none"

    @pytest.mark.parametrize("failures", [1, 2, 3])
    def test_a_failed_lookup_while_building_leaves_the_pack_unstamped(
        self, aircraft_db, failures,
    ):
        """The unknown-aircraft fallback must not be stamped: it would read as
        a change at the next press. ``failures`` counts the lookups that fail
        (equipage, cruise speed, stamp) before the database answers again."""
        from weatherbrief.api.packs import (
            _aircraft_params_stamp, _resolve_cruise_ias_kt, _resolve_equipage,
        )
        from weatherbrief.storage.aircraft import resolve_flight_aircraft

        flight = self._flight(_add_aircraft(aircraft_db, is_default=True, cruise_speed_kt=110))
        left = [failures]

        def flaky(db, f):
            if left[0]:
                left[0] -= 1
                raise RuntimeError("db down")
            return resolve_flight_aircraft(db, f)

        def build(s):
            return _aircraft_params_stamp(
                s, flight, _resolve_equipage(s, flight), _resolve_cruise_ias_kt(s, flight),
            )

        s = aircraft_db()
        try:
            with patch("weatherbrief.storage.aircraft.resolve_flight_aircraft", flaky):
                assert build(s) is None
            assert build(s) == _stamp(aircraft_db, flight)
        finally:
            s.close()

    def test_stamp_survives_the_pack_row(self):
        from weatherbrief.storage.flights import _meta_to_row, _row_to_meta

        flight = _flight()
        pack = _stamped_pack(flight, "a" * 32)
        assert _row_to_meta(_meta_to_row(pack)).aircraft_params_hash == "a" * 32


class TestAircraftStampReachesThePack:
    """``_prepare_refresh`` → options → pipeline result → ``_build_pack_meta`` (#1170)."""

    def test_pipeline_copies_the_option_onto_the_result(self):
        import inspect

        from weatherbrief import pipeline

        src = inspect.getsource(pipeline)
        assert "result.aircraft_params_hash = options.aircraft_params_hash" in src

    def test_build_pack_meta_reads_it_from_the_result(self):
        from pathlib import Path

        from weatherbrief.api.packs import _build_pack_meta
        from weatherbrief.pipeline import BriefingResult

        result = BriefingResult(snapshot=None, snapshot_path=Path("/tmp/none"))
        result.aircraft_params_hash = "b" * 32
        meta = _build_pack_meta(
            "f1", _flight(), _D5, Path("/tmp/pack"), result, as_of_time=_D5,
        )
        assert meta.aircraft_params_hash == "b" * 32

        unset = BriefingResult(snapshot=None, snapshot_path=Path("/tmp/none"))
        meta = _build_pack_meta("f1", _flight(), _D5, Path("/tmp/pack"), unset, as_of_time=_D5)
        assert meta.aircraft_params_hash is None
