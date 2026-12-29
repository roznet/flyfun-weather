"""Per-flight live observation store (#637).

Layout: ``DATA_DIR/packs/{user}/{flight}/live.json`` (+ a tiny
``live_meta.json``), i.e. next to the flight's pack directories rather than in
any one of them. The pack stays immutable — ``briefing.json`` keeps the
observations the assessment saw, which is exactly the baseline the significance
classifier needs — and the store survives a new full pack only long enough to
be recognised as stale: it records the pack it is relative to, and readers
ignore a layer whose pack is not the one they are showing.

Writers are the cheap realtime refresh (a D-0 ↻ press) and the server
live-window tick. Both go through :func:`commit_live_update`, which holds a
per-flight lock across read-classify-write so the alert memory is never lost to
a race, refuses a write for an older pack than the one already stored (the
baseline switch on a full refresh is therefore atomic from a reader's point of
view), and writes via temp file + ``os.replace``.

``live_meta.json`` exists so list endpoints can surface ``live_updated_at``
without parsing a payload that carries the full observed-conditions block.

``live_history.jsonl`` (#643) is the append-only timeline beside them: what
the pilot was shown, and when, over the whole flight day (pack switches
included). See :func:`_history_records` for the record types.
"""

from __future__ import annotations

import json
import logging
import os
import re
import threading
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from weatherbrief.analysis.flight_progress import (
    HISTORY_TYPE as PROGRESS_HISTORY_TYPE,
)
from weatherbrief.analysis.flight_progress import (
    TIME_BASE_PLANNED,
    FlightProgress,
    ProgressEvent,
    progress_events,
)
from weatherbrief.models.analysis import RouteConfig
from weatherbrief.models.live import (
    TRAIL_EXCLUDE,
    LiveChange,
    LiveChanges,
    LiveEvidencePoint,
    LiveGlance,
    LiveLayer,
    LiveLayerResponse,
    LiveProgress,
    LiveRibbon,
    LiveStorms,
)
from weatherbrief.models.observations import RouteObservations, RouteSigmets, as_utc
from weatherbrief.models.observed import ObservedConditions
from weatherbrief.observed.storms import CellFrames
from weatherbrief.tasks.live_highlight import LIVE_HIGHLIGHT_LOG
from weatherbrief.tasks.live_snapshots import LIVE_SNAPSHOTS_FILE, append_highlight, append_snapshot

logger = logging.getLogger(__name__)

LIVE_FILE = "live.json"
LIVE_META_FILE = "live_meta.json"
LIVE_HISTORY_FILE = "live_history.jsonl"
#: How history records are serialised. ``load_progress_events`` pre-filters
#: lines by the compact ``"type":"progress"`` spelling, so both use this.
HISTORY_SEPARATORS = (",", ":")
#: Every per-flight live file: what flight delete/move and retention remove.
#: #697's review log is owned by ``live_highlight`` and listed here so a flight
#: delete takes it with the rest of the layer. Imported rather than repeated —
#: two spellings of a filename drift, and the one that drifts is the one that
#: stops being cleaned up. Safe at module level: ``live_highlight`` imports
#: nothing from this module except inside its functions.
#: A flight dir holding this file is skipped by the live tick: a prod layer
#: imported for local review (``scripts/ops/import_flight.py``) stays as
#: prod wrote it. In ``LIVE_FILES`` so a flight delete takes it too.
LIVE_FROZEN_FILE = "live_frozen"
LIVE_FILES = (
    LIVE_FILE, LIVE_META_FILE, LIVE_HISTORY_FILE, LIVE_HIGHLIGHT_LOG, LIVE_FROZEN_FILE, LIVE_SNAPSHOTS_FILE,
)
#: Retention (#711): the flight-day state and the admin calibration log go at
#: T1; the rest (history, per-tick snapshots, and the meta file the purge reads
#: to find the layer's pack) at the 90-day pass unless the flight is kept.
LIVE_FILES_T1 = (LIVE_FILE, LIVE_HIGHLIGHT_LOG, LIVE_FROZEN_FILE)
LIVE_FILES_KEPT = tuple(n for n in LIVE_FILES if n not in LIVE_FILES_T1)



@dataclass
class CommitTrace:
    """What one :func:`commit_live_update` did, for the latency rows (#751).

    Filled only by a commit that wrote: ``committed_at`` stays None when the
    write was refused as stale. ``records`` is what the tick appended to the
    history (empty when nothing was new, or the history write failed). The
    ``cells_*`` times describe the display file the storms came from.
    ``layer`` is the layer as committed, in memory: its changes still carry
    the never-dumped fields (``evaluated``) the live-alert push reads (#754).
    """

    committed_at: datetime | None = None
    layer: LiveLayer | None = None
    records: list[dict] = field(default_factory=list)
    cells_frame_at: datetime | None = None
    cells_computed_at: datetime | None = None
    cells_received_at: datetime | None = None
    # The tick's progress source and the fix it measured from (#761).
    progress_source: str | None = None
    fix_at: datetime | None = None


_locks: dict[str, threading.Lock] = {}
_locks_guard = threading.Lock()


def flight_dir_for_pack(pack_dir: Path | str) -> Path:
    """The per-flight directory a pack lives in (``.../{user}/{flight}``)."""
    return Path(pack_dir).parent


def _lock_for(flight_dir: Path) -> threading.Lock:
    key = str(flight_dir)
    with _locks_guard:
        lock = _locks.get(key)
        if lock is None:
            lock = _locks[key] = threading.Lock()
        return lock


def _atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    tmp.write_text(text)
    os.replace(tmp, path)


def _parse_dt(value) -> datetime | None:
    if isinstance(value, datetime):
        dt = value
    elif isinstance(value, str) and value:
        try:
            dt = datetime.fromisoformat(value)
        except ValueError:
            return None
    else:
        return None
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt


# --- Read -------------------------------------------------------------------


def load_live(flight_dir: Path | str) -> LiveLayer | None:
    """The stored layer, or None (absent, or unreadable — logged, not raised:
    a corrupt live file must never take the briefing down with it)."""
    path = Path(flight_dir) / LIVE_FILE
    if not path.exists():
        return None
    try:
        return LiveLayer.model_validate_json(path.read_text())
    except Exception:
        logger.warning("Unreadable live layer %s — ignoring", path, exc_info=True)
        return None


def load_live_meta(flight_dir: Path | str) -> dict | None:
    path = Path(flight_dir) / LIVE_META_FILE
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text())
    except Exception:
        return None


def live_for_pack(pack_dir: Path | str) -> LiveLayer | None:
    """The layer if it is relative to *this* pack, else None."""
    pack_dir = Path(pack_dir)
    layer = load_live(flight_dir_for_pack(pack_dir))
    if layer is None or layer.pack_dir_name != pack_dir.name:
        return None
    return layer


def live_updated_at_for_pack(pack_dir: Path | str | None) -> datetime | None:
    """``live_updated_at`` when the flight's live layer belongs to this pack.

    Reads only the small meta file. None for any pack that is not the layer's
    base (older packs never show live data).
    """
    if not pack_dir:
        return None
    pack_dir = Path(pack_dir)
    meta = load_live_meta(flight_dir_for_pack(pack_dir))
    if not meta or meta.get("pack_dir_name") != pack_dir.name:
        return None
    return _parse_dt(meta.get("live_updated_at"))


def highlight_updated_at_for_pack(pack_dir: Path | str | None) -> datetime | None:
    """``highlight_updated_at`` (#815) when the flight's live layer belongs to
    this pack: when a highlight was last patched in after its tick's commit,
    None since the last commit. Reads only the small meta file."""
    if not pack_dir:
        return None
    pack_dir = Path(pack_dir)
    meta = load_live_meta(flight_dir_for_pack(pack_dir))
    if not meta or meta.get("pack_dir_name") != pack_dir.name:
        return None
    return _parse_dt(meta.get("highlight_updated_at"))


def highlight_updated_at_iso(artifact_path: str | None) -> str | None:
    """ISO :func:`highlight_updated_at_for_pack` for a stored ``artifact_path``;
    never raises, like :func:`live_updated_at_iso`."""
    if not artifact_path:
        return None
    try:
        from weatherbrief.storage.flights import _resolve_artifact_path

        ts = highlight_updated_at_for_pack(_resolve_artifact_path(artifact_path))
        return ts.isoformat() if ts is not None else None
    except Exception:
        logger.warning("highlight_updated_at lookup failed for %s", artifact_path, exc_info=True)
        return None


def live_updated_at_iso(artifact_path: str | None) -> str | None:
    """ISO ``live_updated_at`` for a stored ``artifact_path``, or None.

    The one helper behind every pack-meta / flight-list field: resolves the
    path against the current DATA_DIR and never raises (a live-layer problem
    must not fail a listing).
    """
    if not artifact_path:
        return None
    try:
        from weatherbrief.storage.flights import _resolve_artifact_path

        ts = live_updated_at_for_pack(_resolve_artifact_path(artifact_path))
        return ts.isoformat() if ts is not None else None
    except Exception:
        logger.warning("live_updated_at lookup failed for %s", artifact_path, exc_info=True)
        return None


def overlay_live(briefing_data: dict, layer: LiveLayer | None, position_sharing: str) -> dict:
    """Briefing JSON with the live blocks laid over the pack's own.

    Keeps clients that only read the snapshot (older app versions, the HTML
    report) on the newest observations, the way the in-place patch used to.
    The on-disk ``briefing.json`` is never touched. ``position_sharing`` is
    the reader's (:func:`sharing_for_viewer`), required so no caller can
    forget it: with ``none`` the change and delta messages lose their
    estimated times, as on ``/live`` (#760).
    """
    if layer is None:
        return briefing_data
    out = dict(briefing_data)
    if layer.route_observations is not None:
        out["route_observations"] = layer.route_observations.model_dump(mode="json")
    if layer.route_sigmets is not None:
        out["route_sigmets"] = layer.route_sigmets.model_dump(mode="json")
    if layer.observed_conditions is not None:
        out["observed_conditions"] = layer.observed_conditions.model_dump(mode="json")
    if layer.last_refresh_delta is not None:
        out["last_refresh_delta"] = layer.last_refresh_delta.model_dump(mode="json")
    if layer.changes is not None:
        # Never the read-time trail (#669): the overlay is what it was.
        out["live_changes"] = layer.changes.model_dump(mode="json", exclude=TRAIL_EXCLUDE)
    if layer.live_updated_at is not None:
        out["live_updated_at"] = layer.live_updated_at.isoformat()
    if position_sharing == "none":
        live = out.get("live_changes") or {}
        for c in (live.get("changes") or []) + (live.get("recently_cleared") or []):
            if isinstance(c.get("message"), str):
                c["message"] = strip_eta_text(c["message"])
        delta = out.get("last_refresh_delta")
        if layer.last_refresh_delta is not None and isinstance(delta, dict):
            delta["messages"] = [strip_eta_text(m) for m in delta.get("messages") or []]
    return out


def load_briefing_with_live(pack_dir: Path | str, *, position_sharing: str) -> dict | None:
    """``load_briefing`` plus this pack's live layer, if any, as a reader
    with ``position_sharing`` may see it (:func:`overlay_live`)."""
    from weatherbrief.tasks.artifacts import load_briefing

    pack_dir = Path(pack_dir)
    data = load_briefing(pack_dir)
    if data is None:
        return None
    return overlay_live(data, live_for_pack(pack_dir), position_sharing)


def load_live_history(flight_dir: Path | str) -> list[dict]:
    """The flight's history records, oldest first (empty when none).

    A line that does not parse (a write cut short) is skipped, not raised.
    """
    path = Path(flight_dir) / LIVE_HISTORY_FILE
    if not path.exists():
        return []
    out = []
    try:
        text = path.read_text()
    except OSError:
        logger.warning("Unreadable live history %s — ignoring", path, exc_info=True)
        return []
    for line in text.splitlines():
        if not line.strip():
            continue
        try:
            rec = json.loads(line)
        except ValueError:
            logger.warning("Skipping unreadable line in %s", path)
            continue
        if isinstance(rec, dict):
            out.append(rec)
    return out


# --- Write ------------------------------------------------------------------


def load_progress_events(flight_dir: Path | str, *, strict: bool = False) -> tuple[ProgressEvent, ...]:
    """The flight's take-off / landed / fix events (#760), from its history.

    Cheaper than :func:`load_live_history` for callers that need nothing
    else (the live tick's window check): only lines that can be progress
    records are parsed. Never raises unless ``strict``: the write path must
    not validate a new entry against "no entries" because the file could
    not be read.
    """
    path = Path(flight_dir) / LIVE_HISTORY_FILE
    try:
        if not path.exists():
            return ()
        # Spelled with the separators _append_history writes, so a format
        # change there cannot silently hide every entry.
        marker = json.dumps({"type": PROGRESS_HISTORY_TYPE}, separators=HISTORY_SEPARATORS)[1:-1]
        records = []
        for line in path.read_text().splitlines():
            if marker not in line:
                continue
            try:
                rec = json.loads(line)
            except ValueError:
                continue
            if isinstance(rec, dict):
                records.append(rec)
        return progress_events(records)
    except Exception:
        if strict:
            raise
        logger.warning("Unreadable progress events in %s — plan only", path, exc_info=True)
        return ()


def record_progress_event(flight_dir: Path | str, event: ProgressEvent, check=None):
    """Append a progress event to the flight's history (#760), under the same
    lock as the tick's commit so the two appends never interleave. The next
    tick picks it up; nothing is refetched or recomputed here. Raises on a
    write failure: the caller (the endpoint) must not report success.

    ``check(events)`` (optional) is called under the lock with the entries
    already recorded, before the append: it may raise to refuse the entry,
    and its return value is returned. Two concurrent posts then cannot both
    pass a check that only one of them may satisfy. An unreadable history
    raises rather than being checked as empty: nothing is written."""
    def select(events):
        return [event], (check(events) if check is not None else None)

    return record_progress_events(flight_dir, select)


def record_progress_events(flight_dir: Path | str, select):
    """Append the events ``select(recorded)`` picks (#761: a batch of fixes,
    deduplicated against what is recorded), under the commit lock like
    :func:`record_progress_event`. ``select`` returns ``(events, result)``;
    ``result`` is returned. Nothing is written when it picks none."""
    flight_dir = Path(flight_dir)
    with _lock_for(flight_dir):
        events, result = select(load_progress_events(flight_dir, strict=True))
        if events:
            flight_dir.mkdir(parents=True, exist_ok=True)
            _append_history(flight_dir, [e.history_record() for e in events])
        return result


def flight_progress(
    route: RouteConfig | None, departure: datetime | None, now: datetime,
    events: tuple[ProgressEvent, ...] = (),
) -> FlightProgress | None:
    """Where the flight is as of ``now`` (#759): the one progress object every
    live consumer measures against. None without a route. The plan
    (on-time departure, constant speed), corrected by the flight's manual
    take-off / landed ``events`` (#760) and app GPS fixes (#761)."""
    if route is None:
        return None
    return FlightProgress.from_route(route, departure, now, events)


def progress_block(progress: FlightProgress | None) -> LiveProgress | None:
    """The ``progress`` block clients and agents get (#760). None without a
    route. Rounded like the ribbon (0.1 NM, ~10 m)."""
    if progress is None:
        return None
    flown = progress.flown_nm
    pos = progress.position(progress.as_of) if progress.total_nm > 0 else None
    delay = progress.delay_min
    fix, age = progress.fix, progress.fix_age_min
    return LiveProgress(
        source=progress.source,
        as_of=progress.as_of,
        along_nm=round(flown, 1) if flown is not None else None,
        route_nm=round(progress.total_nm, 1),
        lat=round(pos[0], 4) if pos is not None else None,
        lon=round(pos[1], 4) if pos is not None else None,
        fix_at=fix.at if fix is not None else None,
        fix_age_min=round(age, 1) if age is not None else None,
        estimated=progress.estimated,
        off_route=progress.off_route,
        departed_at=progress.takeoff_at,
        eta_destination=progress.arrival,
        landed_at=progress.landed_at,
        delay_min=round(delay) if delay is not None else None,
    )


def _build_storms(
    cells: CellFrames | None,
    route: RouteConfig | None,
    progress: FlightProgress | None,
) -> LiveStorms:
    """The radar storms against the route for this tick (#688). Never raises:
    a failure is an unavailable feed, which falls back to the station rows."""
    from weatherbrief.observed.storms import STORM_CORRIDOR_NM, build_storms

    if route is None or progress is None:
        return LiveStorms(status="unavailable", corridor_nm=STORM_CORRIDOR_NM)
    try:
        ends = (route.waypoints[0].icao, route.waypoints[-1].icao)
        return build_storms(cells or CellFrames("unavailable"), progress, end_icaos=ends)
    except Exception:
        logger.warning("Storm geometry failed — storms unavailable this tick", exc_info=True)
        return LiveStorms(status="unavailable", corridor_nm=STORM_CORRIDOR_NM)


def _mark_briefing_forecast(storms: LiveStorms | None, pack_dir: Path) -> None:
    """Which storms the briefing forecast (#792, §110), from the pack's
    forecast lane. Never raises: without a lane every storm reads unknown."""
    from weatherbrief.tasks.live_recap import load_forecast_lane
    from weatherbrief.tasks.live_significance import mark_briefing_forecast

    try:
        mark_briefing_forecast(storms, load_forecast_lane(pack_dir))
    except Exception:
        logger.warning("Briefing forecast lane unusable for %s", pack_dir, exc_info=True)


def _build_locator(layer: LiveLayer, route: RouteConfig | None, progress: FlightProgress | None):
    """The route locator for this tick (#790): the route's waypoints, the
    ribbon's stations, the coast points. Never raises: without it every
    surface falls back to "N NM along"."""
    if route is None or progress is None or progress.track is None:
        return None
    try:
        from weatherbrief.analysis.route_locator import for_route

        return for_route(route, layer.route_observations, track=progress.track)
    except Exception:
        logger.warning("Route locator failed for %s — NM-along wording this tick", layer.flight_id, exc_info=True)
        return None


def _place_storms(storms: LiveStorms | None, locator, prior: LiveStorms | None) -> None:
    """Each storm's place, in place, keeping last tick's anchor for the same
    lineage while it is still nearly the nearest (the locator's hysteresis)."""
    if locator is None or storms is None:
        return
    before = {st.id: st.place for st in (prior.storms if prior is not None else []) if st.place is not None}
    for st in storms.storms:
        try:
            st.place = locator.locate(st.lat, st.lon, prior=before.get(st.id))
        except Exception:
            logger.warning("Storm %s could not be placed", st.id, exc_info=True)


def _place_observed(observed: ObservedConditions | None, locator) -> None:
    """Re-word the Radar & lightning cards with the tick's full locator (the
    fetch built them against the route's waypoints only, #790)."""
    if observed is None or locator is None:
        return
    try:
        from weatherbrief.observed.summary import build_summary_entries

        observed.summary_entries = build_summary_entries(observed, locator=locator)
    except Exception:
        logger.warning("Observed summary re-wording failed", exc_info=True)


def _build_glance(
    layer: LiveLayer,
    route: RouteConfig | None,
    progress: FlightProgress | None,
    briefing_data: dict,
    cells: CellFrames | None = None,
    locator=None,
) -> tuple[LiveGlance | None, LiveRibbon | None]:
    """The Observed tab's nutshell and ribbon for this tick (#690), and the
    storms' map focus. Never raises: a failure leaves both blocks null (the
    clients then show the details only) and the tick carries on."""
    if route is None or progress is None:
        return None, None
    try:
        from weatherbrief.tasks.live_glance import build_glance

        return build_glance(
            layer, route, progress, alternate_icaos=_alternate_icaos(briefing_data),
            cell_frame=cells.newest if cells is not None else None, locator=locator,
        )
    except Exception:
        # One distinctive line to alert on: a systematic failure blanks the
        # Observed tab's top block on every tick, and the agent glance then
        # reads null as if not built yet.
        logger.exception("LIVE_GLANCE_FAILED flight=%s — glance/ribbon null this tick", layer.flight_id)
        return None, None


def route_destination(route: RouteConfig | None) -> tuple[float, float] | None:
    """(lat, lon) of the route's destination, for SIGMET-at-destination."""
    if route is None or not route.waypoints:
        return None
    dest = route.waypoints[-1]
    return dest.lat, dest.lon


def _alternate_icaos(briefing_data: dict) -> list[str]:
    alts = (briefing_data.get("alternates") or {}).get("alternates") or []
    return [a.get("icao") for a in alts if isinstance(a, dict) and a.get("icao")]


def _baseline_blocks(briefing_data: dict):
    def _v(model, key):
        raw = briefing_data.get(key)
        if not raw:
            return None
        try:
            return model.model_validate(raw)
        except Exception:
            logger.warning("Unreadable baseline %s — skipped", key, exc_info=True)
            return None

    return (
        _v(RouteObservations, "route_observations"),
        _v(RouteSigmets, "route_sigmets"),
        _v(ObservedConditions, "observed_conditions"),
    )


def _seed_missing_baselines(
    layer: LiveLayer,
    base_obs: RouteObservations | None,
    base_sigmets: RouteSigmets | None,
    base_observed: ObservedConditions | None,
    now: datetime,
):
    """Fill the baseline blocks the pack lacks from the layer's starting point.

    A pack built before flight day carries no observations or SIGMETs (they
    are D-0 only), so there is nothing to measure a change against. The first
    live fetch of such a block becomes its baseline, kept on the layer: no
    change on that tick, and changes from then on are "since live tracking
    began". Returns the four baselines plus whether the observations baseline
    (the one the panel's "since" refers to) came from the live start.

    ``seeded_at`` is when the *observations* seeded — it becomes the panel's
    ``baseline_at`` — so a SIGMET block seeding a tick earlier (the METAR fetch
    failed that tick) does not make "since live tracking began" too early.
    """
    latest = layer.route_observations
    # A complete fetch only: an airport missing from the baseline because its
    # request failed could never show a change.
    if base_obs is None and layer.seeded_observations is None and latest is not None \
            and not latest.metar_failed and not latest.taf_failed:
        layer.seeded_observations = layer.route_observations.model_copy(deep=True)
        layer.seeded_at = now
    if base_sigmets is None and layer.seeded_sigmets is None and layer.route_sigmets is not None:
        layer.seeded_sigmets = layer.route_sigmets.model_copy(deep=True)
    if base_observed is None and layer.seeded_observed is None and layer.observed_conditions is not None:
        layer.seeded_observed = layer.observed_conditions.model_copy(deep=True)
    seeded = base_obs is None and layer.seeded_observations is not None
    return (
        base_obs if base_obs is not None else layer.seeded_observations,
        base_sigmets if base_sigmets is not None else layer.seeded_sigmets,
        base_observed if base_observed is not None else layer.seeded_observed,
        seeded,
    )


def _is_older_pack(candidate: str, than: str) -> bool:
    a, b = _parse_dt(candidate), _parse_dt(than)
    if a is None or b is None:
        return False
    return a < b


# --- History (#643) -----------------------------------------------------------


def change_identity(c: LiveChange) -> tuple:
    """A change is the same change while its key, direction, value and tier
    hold: a message-only difference (a SPECI suffix, a new detail) is not a
    new event. The scenario replay uses the same identity."""
    return (c.key, c.direction, c.to_value, c.tier)


def _iso(dt: datetime | None) -> str | None:
    return dt.isoformat() if dt is not None else None


def _report_records(
    observations: RouteObservations | None, sigmets: RouteSigmets | None,
) -> list[tuple[tuple, dict]]:
    """(dedupe key, record body) for every raw report in these blocks.

    ``seen_at`` is the block's fetch time: when the report was known to us
    (the scenario rebuild uses it as the SIGMET issue time). It is written
    only when it differs from the record's ``tick_at`` (a pack's own
    baseline reports); readers default to ``tick_at``.
    """
    out: list[tuple[tuple, dict]] = []
    if observations is not None:
        seen = _iso(observations.fetch_time)
        for a in observations.airports:
            if a.metar_raw and a.metar_time is not None:
                out.append((("metar", a.icao, _iso(a.metar_time), a.metar_raw), {
                    "kind": "metar", "icao": a.icao, "seen_at": seen,
                    "report_type": a.metar_report_type, "observed_at": _iso(a.metar_time),
                    # For the trail's category strip (#669); files written
                    # before it are re-parsed from ``raw`` on read.
                    "flight_category": a.metar_flight_category,
                    "raw": a.metar_raw,
                }))
            if a.taf_raw:
                issued = _iso(a.taf_issue_time)
                out.append((("taf", a.icao, issued or a.taf_raw), {
                    "kind": "taf", "icao": a.icao, "seen_at": seen,
                    "issued_at": issued, "raw": a.taf_raw,
                }))
    if sigmets is not None:
        seen = _iso(sigmets.fetch_time)
        for sg in sigmets.sigmets:
            # The raw text carries the polygon, but nothing here parses raw
            # SIGMET text back, so the structured fields go along (a few
            # SIGMETs per flight, ~1 KB each).
            out.append((("sigmet", sg.fir_id, sg.raw_text or str(sg.valid_from)), {
                "kind": "sigmet", "fir_id": sg.fir_id, "seen_at": seen,
                "valid_from": _iso(sg.valid_from), "valid_to": _iso(sg.valid_to),
                "raw": sg.raw_text,
                "sigmet": sg.model_dump(mode="json", exclude={"raw_text"}),
            }))
    return out


def _report_key(rec: dict) -> tuple | None:
    kind = rec.get("kind")
    if kind == "metar":
        return ("metar", rec.get("icao"), rec.get("observed_at"), rec.get("raw"))
    if kind == "taf":
        return ("taf", rec.get("icao"), rec.get("issued_at") or rec.get("raw"))
    if kind == "sigmet":
        return ("sigmet", rec.get("fir_id"), rec.get("raw") or rec.get("valid_from"))
    return None


def _history_records(
    history: list[dict],
    shown: list[LiveChange],
    layer: LiveLayer,
    *,
    briefing_data: dict,
    observations: RouteObservations | None,
    sigmets: RouteSigmets | None,
    now: datetime,
) -> list[dict]:
    """What this tick adds to the history, in order.

    - ``pack``: the layer's pack is not the last one the history recorded
      (the first write, or a full refresh). The briefing's own observations
      and SIGMETs are recorded as reports with it, so its baseline can be
      rebuilt even if a report was superseded before the next tick.
    - ``report``: each METAR/SPECI, TAF and SIGMET the first time it is seen.
    - ``event``: each change appearing (``appeared``, with ``new_alert``) or
      clearing (``cleared``, carrying the last message shown) since the
      previous tick, regardless of pack: one timeline for the flight day.
    - ``evidence``: after a radar/lightning ``appeared`` event, the route
      points that triggered it.

    ``shown`` is the change list the history last recorded as on screen.
    """
    base = {"tick_at": now.isoformat(), "pack_timestamp": layer.pack_timestamp}
    out: list[dict] = []

    last_pack = next((r for r in reversed(history) if r.get("type") == "pack"), None)
    reports = _report_records(observations, sigmets)
    if last_pack is None or last_pack.get("pack_dir_name") != layer.pack_dir_name:
        base_obs, base_sigmets, _ = _baseline_blocks(briefing_data)
        out.append({
            **base, "type": "pack", "pack_dir_name": layer.pack_dir_name,
            "previous_pack_timestamp": last_pack.get("pack_timestamp") if last_pack else None,
            "has_observations": base_obs is not None,
            "corridor_nm": (observations or base_obs).corridor_nm if (observations or base_obs) else None,
            "sigmet_corridor_nm": (sigmets or base_sigmets).corridor_nm if (sigmets or base_sigmets) else None,
        })
        reports = _report_records(base_obs, base_sigmets) + reports

    seen = {_report_key(r) for r in history if r.get("type") == "report"}
    for key, body in reports:
        if key in seen:
            continue
        seen.add(key)
        if body["seen_at"] == base["tick_at"]:
            del body["seen_at"]  # the common case; readers default to tick_at
        out.append({**base, "type": "report", **body})

    current = layer.changes.changes if layer.changes is not None else []
    before = {change_identity(c): c for c in shown}
    after = {change_identity(c): c for c in current}
    last_evidence = _last_evidence(history)
    for ident, c in after.items():
        if ident in before:
            # Radar/lightning keep one identity while the echo lasts (#682):
            # record its evidence again when the peak or span moves enough.
            if c.evidence and _evidence_moved(c.evidence, last_evidence.get(c.key)):
                out.append(_evidence_record(base, c))
            continue
        out.append({**base, "type": "event", "event": "appeared", "change": c.model_dump(mode="json", exclude_none=True)})
        if c.evidence:
            out.append(_evidence_record(base, c))
    for ident, c in before.items():
        if ident not in after:
            out.append({**base, "type": "event", "event": "cleared", "change": c.model_dump(mode="json", exclude_none=True)})
    out += _estimate_records(base, history, layer)
    return out


#: Estimates logged per tick at most (nearest along-track first): bounds a
#: showery day's history growth (~300 B a record).
ESTIMATES_PER_TICK = 25


def _estimate_records(base: dict, history: list[dict], layer: LiveLayer) -> list[dict]:
    """One ``estimate`` record per storm with an estimate (#688 addendum):
    closest approach at current motion, for ``review.py score-estimates``.
    Once per storm per cell frame: a ↻ on the same frame adds nothing.
    ``progress_source`` says which schedule the 4-D track came from (#760),
    so the scoring can split plan-only estimates from corrected ones."""
    storms = layer.storms
    if storms is None or storms.status != "available" or storms.frame_time is None:
        return []
    frame = storms.frame_time.isoformat()
    logged = {(r.get("storm_id"), r.get("frame_time")) for r in history if r.get("type") == "estimate"}
    out: list[dict] = []
    for st in storms.storms:
        if st.estimate is None or (st.id, frame) in logged:
            continue
        out.append({
            **base, "type": "estimate", "storm_id": st.id, "cell_ids": st.cell_ids,
            "frame_time": frame, "lat": st.lat, "lon": st.lon,
            "peak_dbz": st.peak_dbz, "motion_status": st.motion_status,
            "speed_kt": st.speed_kt, "toward_deg": st.toward_deg,
            "along_nm": st.along_nm, "offtrack_nm": st.offtrack_nm, "cross_nm": st.cross_nm,
            "minutes_to_abeam": st.minutes_to_abeam,
            "progress_source": layer.progress.source if layer.progress is not None else None,
            **st.estimate.model_dump(mode="json"),
        })
        if len(out) >= ESTIMATES_PER_TICK:
            break
    return out


#: A continuing radar/lightning change records its evidence again when the
#: peak echo moves by this much, or either end of its along-route span by
#: ``EVIDENCE_SPAN_NM`` (#682). Smaller moves are tick-to-tick noise.
EVIDENCE_PEAK_DBZ = 5.0
EVIDENCE_SPAN_NM = 10.0


def _evidence_record(base: dict, c: LiveChange) -> dict:
    return {
        **base, "type": "evidence", "key": c.key, "kind": c.kind, "source": c.source,
        "observed_at": _iso(c.observed_at),
        "points": [p.model_dump(mode="json") for p in c.evidence or []],
    }


def _last_evidence(history: list[dict]) -> dict[str, list[dict]]:
    """Change key -> the points of its latest evidence record (one pass)."""
    out: dict[str, list[dict]] = {}
    for r in history:
        if r.get("type") == "evidence" and r.get("key"):
            out[r["key"]] = r.get("points") or []
    return out


def _evidence_moved(points: list[LiveEvidencePoint], last: list[dict] | None) -> bool:
    """The peak dBZ or the along-route span moved materially since the last
    evidence recorded for this change (or none was recorded)."""
    if last is None:
        return True

    def summary(dbz: list[float], dist: list[float]) -> tuple:
        return (max(dbz) if dbz else None, min(dist) if dist else None, max(dist) if dist else None)

    now_peak, now_lo, now_hi = summary(
        [p.max_dbz for p in points if p.max_dbz is not None],
        [p.enroute_distance_nm for p in points if p.enroute_distance_nm is not None],
    )
    was_peak, was_lo, was_hi = summary(
        [p["max_dbz"] for p in last if p.get("max_dbz") is not None],
        [p["enroute_distance_nm"] for p in last if p.get("enroute_distance_nm") is not None],
    )

    def moved(a, b, by):
        if a is None or b is None:
            return (a is None) != (b is None)
        return abs(a - b) >= by

    return (
        moved(now_peak, was_peak, EVIDENCE_PEAK_DBZ)
        or moved(now_lo, was_lo, EVIDENCE_SPAN_NM)
        or moved(now_hi, was_hi, EVIDENCE_SPAN_NM)
    )


def _shown_from_history(history: list[dict], stored: LiveLayer | None) -> list[LiveChange]:
    """The changes on screen as the history last recorded them: every
    ``appeared`` not yet ``cleared``. Diffing against this rather than the
    stored layer alone means a tick whose history write failed is not lost:
    its events land, late, on the next tick that writes. The stored layer
    still supplies each change's latest form (a cleared event carries the
    last message shown, SPECI suffix included)."""
    latest = {change_identity(c): c for c in (stored.changes.changes if stored and stored.changes else [])}
    shown: dict[tuple, LiveChange] = {}
    for r in history:
        if r.get("type") != "event":
            continue
        c = LiveChange.model_validate(r["change"])
        if r.get("event") == "appeared":
            shown[change_identity(c)] = c
        else:
            shown.pop(change_identity(c), None)
    # The display order where the layer has it; history-only changes after.
    return [c for ident, c in latest.items() if ident in shown] + [
        c for ident, c in shown.items() if ident not in latest
    ]


def _append_history(flight_dir: Path, records: list[dict]) -> None:
    if not records:
        return
    path = flight_dir / LIVE_HISTORY_FILE
    lines = "".join(json.dumps(r, separators=HISTORY_SEPARATORS) + "\n" for r in records)
    with open(path, "a+b") as f:
        # A previous append cut short would glue this record onto its tail.
        f.seek(0, os.SEEK_END)
        if f.tell() > 0:
            f.seek(-1, os.SEEK_END)
            if f.read(1) != b"\n":
                lines = "\n" + lines
        f.write(lines.encode())


def _record_history(
    flight_dir: Path,
    stored: LiveLayer | None,
    layer: LiveLayer,
    trace: CommitTrace | None = None,
    history: list[dict] | None = None,
    **kwargs,
) -> None:
    """Append this tick to the history. Never raises: a history problem must
    not fail the tick or the ↻ press. ``history`` is the file as the commit
    already read it (under the same lock), else it is read here."""
    try:
        if history is None:
            history = load_live_history(flight_dir)
        # A history only starting (first write, or a flight already live
        # when #643 shipped) shows nothing yet: everything on screen is
        # recorded as appearing now.
        records = _history_records(history, _shown_from_history(history, stored), layer, **kwargs)
        _append_history(flight_dir, records)
        if trace is not None:
            trace.records = records
    except Exception:
        logger.warning("Live history write failed for %s — tick kept", flight_dir, exc_info=True)


def commit_live_update(
    pack_dir: Path | str,
    *,
    briefing_data: dict,
    observations: RouteObservations | None,
    sigmets: RouteSigmets | None,
    observed: ObservedConditions | None,
    started_at: datetime,
    flight_id: str | None = None,
    pack_timestamp: str | None = None,
    now: datetime | None = None,
    cells: CellFrames | None = None,
    trace: CommitTrace | None = None,
) -> LiveLayer | None:
    """Fold one refresh into the flight's live layer and persist it.

    ``cells`` is the cells feed as of this tick (#688): the radar storms are
    rebuilt from it every tick. None reads as a dark feed (the classifier's
    station and radar-ring fallback).

    ``trace`` (optional) is filled with what the commit did, for the live
    tick's latency row (#751).

    ``None`` blocks keep the stored value (a SIGMET fetch failing this tick
    must not blank the SIGMETs). Returns the stored layer, or None when the
    write was refused as stale: the store already belongs to a newer pack, or
    another writer committed after this computation started.
    """
    from weatherbrief.tasks.artifacts import parse_target_time
    from weatherbrief.tasks.live_significance import (
        ClassifierMemory,
        airport_roles,
        classify_changes,
        worsening_delta,
    )

    pack_dir = Path(pack_dir)
    flight_dir = flight_dir_for_pack(pack_dir)
    now = now or datetime.now(timezone.utc)
    pack_timestamp = pack_timestamp or pack_dir.name
    flight_id = flight_id or flight_dir.name

    with _lock_for(flight_dir):
        prior = stored = load_live(flight_dir)
        if prior is not None and prior.pack_dir_name != pack_dir.name:
            if _is_older_pack(pack_timestamp, prior.pack_timestamp):
                logger.info(
                    "Live update for %s dropped: pack %s is older than stored %s",
                    flight_id, pack_timestamp, prior.pack_timestamp,
                )
                return None
            prior = None  # a new pack: fresh baseline, fresh alert memory
        if (
            prior is not None
            and prior.live_updated_at is not None
            and prior.live_updated_at > started_at
        ):
            logger.info("Live update for %s dropped: a newer write landed first", flight_id)
            return None

        layer = prior.model_copy(deep=True) if prior is not None else LiveLayer(
            flight_id=flight_id,
            pack_timestamp=pack_timestamp,
            pack_dir_name=pack_dir.name,
        )
        if prior is None and stored is not None and stored.push_state is not None \
                and stored.push_state.started_at is not None:
            # A new pack after Start (#968): the push's known level and ratchets
            # carry over, so a refresh cannot re-push an IFR already sent.
            layer.push_state = stored.push_state.carried_over()
        if observations is not None:
            layer.route_observations = observations
            if observations.metars_refreshed:
                layer.observations_updated_at = now
            elif layer.observations_updated_at is None:
                layer.observations_updated_at = as_utc(observations.fetch_time)
        if sigmets is not None:
            layer.route_sigmets = sigmets
            layer.sigmets_updated_at = now
        if observed is not None:
            layer.observed_conditions = observed
            layer.observed_updated_at = now

        try:
            route = RouteConfig.model_validate(briefing_data["route"])
            route_icaos = [wp.icao for wp in route.waypoints]
            departure = parse_target_time(briefing_data)
        except Exception:
            # Without a route there are no roles: every airport would be
            # classified as a corridor field and alerts silently suppressed.
            logger.warning(
                "Live update for %s: briefing route unreadable — alert tier disabled this tick",
                flight_id, exc_info=True,
            )
            route, route_icaos, departure = None, [], None

        base_obs, base_sigmets, base_observed = _baseline_blocks(briefing_data)
        base_obs, base_sigmets, base_observed, seeded = _seed_missing_baselines(
            layer, base_obs, base_sigmets, base_observed, now,
        )
        # Read once under the lock: the progress events (#760) and the diff
        # the history append needs both come from it.
        history = load_live_history(flight_dir)
        progress = flight_progress(route, departure, now, progress_events(history))
        layer.progress = progress_block(progress)
        layer.storms = _build_storms(cells, route, progress)
        _mark_briefing_forecast(layer.storms, pack_dir)
        locator = _build_locator(layer, route, progress)
        _place_storms(layer.storms, locator, prior.storms if prior is not None else None)
        _place_observed(layer.observed_conditions, locator)
        memory = ClassifierMemory(
            alerted=dict(prior.alerted) if prior else {},
            sigmets={t.key: t for t in prior.sigmet_traces} if prior else {},
        )
        changes, memory = classify_changes(
            baseline_obs=base_obs,
            latest_obs=layer.route_observations,
            baseline_sigmets=base_sigmets,
            latest_sigmets=layer.route_sigmets,
            baseline_observed=base_observed,
            latest_observed=layer.observed_conditions,
            roles=airport_roles(route_icaos, _alternate_icaos(briefing_data)),
            destination=route_destination(route),
            # Relevance from what is known, not the schedule estimate (#967).
            departure_at=progress.left_departure_at if progress is not None else None,
            arrival_at=progress.arrival if progress is not None else None,
            baseline_at=layer.seeded_at if seeded else _parse_dt(pack_timestamp),
            flown_nm=progress.passed_nm if progress is not None else None,
            memory=memory,
            now=now,
            storms=layer.storms,
            locator=locator,
            progress_observed=progress is not None and progress.time_base != TIME_BASE_PLANNED,
        )
        if seeded:
            changes.baseline_source = "live_start"
        layer.changes = changes
        layer.glance, layer.ribbon = _build_glance(layer, route, progress, briefing_data, cells, locator)
        # The glance is rebuilt wholesale, so #697's highlight has to be
        # carried over here or every tick loses it and pays for a new one.
        # Pure computation — the model call happens after this commit returns.
        from weatherbrief.tasks.live_highlight import carry_forward

        carry_forward(stored, layer)
        layer.last_refresh_delta = worsening_delta(changes)
        layer.alerted = memory.alerted
        layer.sigmet_traces = list(memory.sigmets.values())
        layer.live_updated_at = now
        layer.highlight_updated_at = None

        _atomic_write(flight_dir / LIVE_FILE, layer.model_dump_json(exclude={"changes": TRAIL_EXCLUDE}))
        _atomic_write(flight_dir / LIVE_META_FILE, json.dumps({
            "pack_dir_name": layer.pack_dir_name,
            "pack_timestamp": layer.pack_timestamp,
            "live_updated_at": now.isoformat(),
        }))
        if trace is not None:
            trace.committed_at = now
            trace.layer = layer
            if layer.progress is not None:
                trace.progress_source = layer.progress.source
                trace.fix_at = layer.progress.fix_at
            if cells is not None and cells.newest is not None and layer.storms is not None:
                trace.cells_frame_at = layer.storms.frame_time
                trace.cells_computed_at = cells.computed_at
                trace.cells_received_at = cells.received_at
        _record_history(
            flight_dir, stored, layer, trace, history, briefing_data=briefing_data,
            observations=observations, sigmets=sigmets, now=now,
        )
        # What the Observed section shows as of this tick (#711), for replay
        # and the debrief recap.
        append_snapshot(flight_dir, layer, tick_at=now, progress=progress)
        return layer


def patch_highlight(
    flight_dir: Path | str,
    highlight,
    *,
    pack_timestamp: str,
    as_of: datetime,
) -> bool:
    """Attach a generated highlight to the stored layer (#697). True if written.

    A second, tiny write under the same lock as ``commit_live_update``, so the
    model call sits off the tick's critical path: the deterministic blocks are
    already on disk and servable before this runs.

    Refuses rather than overwrite when the layer has moved on — a different
    pack, or a tick that committed while the model was generating. The
    highlight was written from *those* facts, and attaching it to newer ones is
    exactly the stale-text bug the facts hash exists to prevent. The next tick
    generates its own, so there is nothing to retry.
    """
    flight_dir = Path(flight_dir)
    with _lock_for(flight_dir):
        layer = load_live(flight_dir)
        if layer is None or layer.pack_timestamp != pack_timestamp:
            return False
        if layer.glance is None:
            return False
        if layer.glance.as_of != as_of:
            # A newer tick committed: its own highlight is on the way.
            return False
        layer.glance.highlight = highlight
        # Not ``live_updated_at``: that is the tick's identity (the stale-write
        # check above, the latency join, snapshots). Clients fetch ``/live``
        # only when a stamp moves, so the late highlight carries its own, in
        # the meta file too, which ``/packs/latest`` reads (#815).
        layer.highlight_updated_at = datetime.now(timezone.utc)
        _atomic_write(flight_dir / LIVE_FILE, layer.model_dump_json(exclude={"changes": TRAIL_EXCLUDE}))
        meta = load_live_meta(flight_dir) or {}
        if meta.get("pack_dir_name") == layer.pack_dir_name:
            meta["highlight_updated_at"] = layer.highlight_updated_at.isoformat()
            _atomic_write(flight_dir / LIVE_META_FILE, json.dumps(meta))
        if layer.live_updated_at is not None:
            append_highlight(flight_dir, highlight, tick_at=layer.live_updated_at)
        return True


def patch_push_state(flight_dir: Path | str, state, *, pack_timestamp: str) -> bool:
    """Store the live-alert push memory on the layer (#754). True if written.

    Like :func:`patch_highlight`, a small write under the commit lock after
    the tick's commit. It only checks the pack: a ↻ press that committed in
    between leaves the push memory valid (the press never pushes), but a new
    pack has reset the layer and its memory with it.
    """
    flight_dir = Path(flight_dir)
    with _lock_for(flight_dir):
        layer = load_live(flight_dir)
        if layer is None or layer.pack_timestamp != pack_timestamp:
            return False
        layer.push_state = state
        _atomic_write(flight_dir / LIVE_FILE, layer.model_dump_json(exclude={"changes": TRAIL_EXCLUDE}))
        return True


# --- Position sharing (#759, #760) -------------------------------------------

#: Per-flight ``position_sharing`` values: what a viewer who is not the owner
#: sees of where the flight is. The owner always gets ``full``.
#:
#: - ``full``: everything, the progress position included.
#: - ``along_route`` (default): progress along the route (``along_nm``), ETAs
#:   and abeam times, but no lat/lon of the progress block. Reveals position
#:   to within the route's cross-track error, so help text says "progress
#:   along the route", never "private".
#: - ``none``: no progress block, no ETAs (ribbon, storms, change and glance
#:   wording) and no storm estimate. Rows still drop passed airports, so
#:   coarse progress stays inferable (accepted in #759).
POSITION_SHARING_VALUES = ("none", "along_route", "full")
DEFAULT_POSITION_SHARING = "along_route"

#: Estimated times the live wording carries: the storm rows' ", abeam ~10:20Z"
#: / ", arrival ~…" / ", reached ~10:20Z–10:40Z" and the glance's
#: "… at 80 NM ~10:20Z". Only ETAs use the "~" form.
_ETA_TEXT = re.compile(r"(?:, (?:abeam|arrival|reached))? ~\d{2}:\d{2}Z(?:–\d{2}:\d{2}Z)?")


def sharing_for_viewer(owner_id: str | None, viewer_id: str | None, position_sharing: str | None) -> str:
    """What ``viewer_id`` may see of the owner's progress: ``full`` for the
    owner, else the flight's setting (an unknown value reads as the default)."""
    if viewer_id is not None and viewer_id == owner_id:
        return "full"
    return position_sharing if position_sharing in POSITION_SHARING_VALUES else DEFAULT_POSITION_SHARING


def strip_eta_text(text: str) -> str:
    """``text`` without its estimated times (``position_sharing=none``)."""
    return _ETA_TEXT.sub("", text)


def redact_progress(progress: LiveProgress | None, sharing: str) -> LiveProgress | None:
    if progress is None or sharing == "full":
        return progress
    if sharing == "none":
        return None
    return progress.model_copy(update={"lat": None, "lon": None})


def redact_live(resp: LiveLayerResponse, sharing: str) -> LiveLayerResponse:
    """The ``/live`` body as a viewer with ``sharing`` may see it (the one
    helper for ``/live`` and the share pages, which read it)."""
    if sharing == "full":
        return resp
    out = resp.model_copy(deep=True)
    out.progress = redact_progress(out.progress, sharing)
    if sharing != "none":
        return out
    if out.storms is not None:
        for st in out.storms.storms:
            st.abeam_eta = st.minutes_to_abeam = st.estimate = None
    # The METAR/TAF rows' ETA hour (#880 review): ``eta_hour_offset`` and the
    # TAF strip's ``is_eta`` follow the live ETA. The rows themselves stay:
    # their at-ETA reading is the TAF, not a position.
    rows = list(out.route_observations.airports) if out.route_observations is not None else []
    if out.glance is not None:
        rows += [b.airport for b in (out.glance.departure, out.glance.destination)
                 if b is not None and b.airport is not None]
    for row in rows:
        row.eta_hour_offset = None
        for hour in row.taf_hours:
            hour.is_eta = False
    if out.ribbon is not None:
        r = out.ribbon
        r.flown_nm = r.arrival_at = None
        for wp in r.waypoints:
            wp.eta = None
        for seg in r.segments:
            seg.eta_from = seg.eta_to = None
        for st in r.stations:
            st.eta = None
    if out.glance is not None:
        for ln in out.glance.lines:
            ln.text = strip_eta_text(ln.text)
        # The strip is the progress block in words (#816).
        out.glance.flight = None
        if out.glance.destination is not None:
            d = out.glance.destination
            d.eta = None
            # Its clauses carry no estimate today; stripped anyway so a future
            # wording change cannot leak one (#816 review).
            d.metar_text, d.taf_text, d.cells_text = (
                strip_eta_text(d.metar_text), strip_eta_text(d.taf_text), strip_eta_text(d.cells_text))
            d.wind_text = strip_eta_text(d.wind_text) if d.wind_text else d.wind_text
            d.lightning_text = strip_eta_text(d.lightning_text) if d.lightning_text else d.lightning_text
            for c in d.cells:
                c.text = strip_eta_text(c.text)
        if out.glance.departure is not None:
            d = out.glance.departure
            d.etd = None
            d.metar_text, d.taf_text, d.cells_text = (
                strip_eta_text(d.metar_text), strip_eta_text(d.taf_text), strip_eta_text(d.cells_text))
            d.wind_text = strip_eta_text(d.wind_text) if d.wind_text else d.wind_text
            d.lightning_text = strip_eta_text(d.lightning_text) if d.lightning_text else d.lightning_text
            for c in d.cells:
                c.text = strip_eta_text(c.text)
            # Folded from take-off entries only (#880): a fold the app's
            # positions gave would say where the flight is.
            if d.folded_source != "takeoff":
                d.folded, d.folded_at, d.folded_source, d.folded_text = False, None, None, None
            elif d.folded_text:
                d.folded_text = strip_eta_text(d.folded_text)
        # Model-written: its times may not match the ~HH:MMZ pattern.
        out.glance.highlight = None
    if out.changes is not None:
        for c in out.changes.changes + (out.changes.recently_cleared or []):
            c.message = strip_eta_text(c.message)
    if out.last_refresh_delta is not None:
        out.last_refresh_delta.messages = [strip_eta_text(m) for m in out.last_refresh_delta.messages]
    return out


def redact_tick(resp, sharing: str):
    """A replayed tick (``/live/at``, a ``LiveTickResponse``) as a viewer with
    ``sharing`` may see it: :func:`redact_live`, plus its ``progress`` dict
    (no position for ``along_route``, nothing for ``none``)."""
    if sharing == "full":
        return resp
    progress = resp.progress
    out = redact_live(resp.model_copy(update={"progress": None}), sharing)
    if sharing != "none" and progress:
        out.progress = {k: v for k, v in progress.items() if k not in ("lat", "lon")}
    return out


def redact_tick_index(ticks: list[dict], sharing: str) -> list[dict]:
    """``/live/ticks`` entries as a viewer with ``sharing`` may see them:
    with ``none``, no along-route position or its source."""
    if sharing != "none":
        return ticks
    return [{**t, "flown_nm": None, "progress_source": None} for t in ticks]


def redact_summary(summary: dict | None, sharing: str) -> dict | None:
    """:func:`summarize_live`'s block as a viewer with ``sharing`` may see it
    (the agent ``live`` block and the flight-day email)."""
    if summary is None or sharing == "full":
        return summary
    out = json.loads(json.dumps(summary))
    progress = out.get("progress")
    if sharing == "none":
        out["progress"] = None
        if out.get("glance"):
            out["glance"]["flight"] = None
            dep = out["glance"].get("departure")
            if dep and dep.get("folded_source") != "takeoff":
                dep["folded"], dep["folded_source"] = False, None
            for block in (dep, out["glance"].get("destination")):
                for key in ("metar_text", "taf_text", "wind_text", "cells_text"):
                    if block and isinstance(block.get(key), str):
                        block[key] = strip_eta_text(block[key])
        for ln in (out.get("glance") or {}).get("lines") or []:
            ln["text"] = strip_eta_text(ln["text"])
        out["highlight"] = None  # model-written, as in redact_live
        for c in (out.get("changes") or []) + (out.get("recently_cleared") or []):
            if isinstance(c.get("message"), str):
                c["message"] = strip_eta_text(c["message"])
    elif progress:
        progress["lat"] = progress["lon"] = None
    return out


# --- Agent summary (#641) ---------------------------------------------------

#: Guardrail the agents see inside the ``live`` block (MCP ``get_briefing`` and
#: the ChatGPT ``getBriefing`` action share it through :func:`live_summary`).
LIVE_NOTE = (
    "Newest observations since the briefing was built (METAR, route SIGMETs) "
    "and the significant changes they show. The digest, advisories and grade "
    "were written before these, at digest_written_at, and are never re-graded "
    "by them: lead with any alert-tier change on flight day, and say the "
    "digest predates it rather than reconciling the two. glance holds the "
    "same at-a-glance lines the app shows (one per flight phase, observations "
    "only, 'unavailable' means the source could not be read, not clear): use "
    "them as the overview; glance.flight is the app's flight strip (where the "
    "flight is and its ETA, in words). highlight is the one-line summary the app shows "
    "above them (null when there is none): quote it like the glance lines, and "
    "say it was written at its written_at, which can be older than "
    "live_updated_at. progress is where the layer places the flight: source "
    "'plan' is the planned schedule, 'plan+takeoff' the plan corrected by "
    "the pilot's recorded take-off or landing, 'app' the pilot's phone GPS "
    "(fix_at / fix_age_min: the fix used; estimated: extrapolated from the "
    "plan or a fix over 20 min old; off_route: that fix was over 10 NM off "
    "the route). departed_at / landed_at are observed (entered or seen by "
    "the GPS); null means not observed, not 'not departed'. progress is "
    "null when the owner does not share it. times_today of 2 or "
    "more means the change has come and gone today (bouncing, not building); "
    "recently_cleared lists what cleared in the last hour. "
    "sigmets_at_briefing_unavailable: true means the SIGMET source did not "
    "respond when the briefing was built: the digest's silence on SIGMETs is "
    "'not checked', not 'none'. sigmets_live_unchecked: true means no live "
    "SIGMET fetch has succeeded yet: sigmets_total 0 is 'not checked', not 'none'."
)

#: Size limits — the block rides on every get_briefing call. SIGMETs on a
#: route are few (a dozen is already a busy morning); the cap only bounds a
#: pathological fetch.
LIVE_SUMMARY_MAX_CHANGES = 12
LIVE_SUMMARY_MAX_SIGMETS = 20
#: Changes that cleared in the last hour (#669 D3).
LIVE_SUMMARY_MAX_CLEARED = 6

_TIER_ORDER = {"alert": 0, "highlight": 1}
_ROLE_ORDER = {"destination": 0, "departure": 1, "alternate": 2, "route": 3}


def _nm(value: float | None) -> float | None:
    return round(value, 1) if value is not None else None


def summarize_live(layer: LiveLayer, briefing_data: dict, changes: LiveChanges | None = None) -> dict:
    """The compact ``live`` block an agent gets with a briefing.

    ``changes`` overrides the layer's with the read-time trails (#669): each
    change then carries ``times_today`` (how often it has come on screen over
    the flight day, so "bouncing" is visible) and ``recently_cleared`` lists
    what cleared on the weather in the last hour (key, message, cleared_at;
    capped at :data:`LIVE_SUMMARY_MAX_CLEARED`). No trails or report strips:
    agents need the fact, not the picture.

    Changes are ordered alert → highlight, worsening first, destination →
    departure → alternate → route, newest evidence first; capped at
    :data:`LIVE_SUMMARY_MAX_CHANGES` (``changes_total`` keeps the full count).
    SIGMETs carry no polygon or raw text; airports are only the briefing's
    departure, destination and top alternates (the classifier's own roles), in
    that order, when the corridor fetch has them. No observed-conditions
    arrays — this is a hook, the full picture is the web briefing.
    """
    from weatherbrief.tasks.live_significance import (
        _DIRECTION_ORDER,
        _sigmet_key_str,
        _sigmet_label,
        airport_roles,
    )

    changes = changes if changes is not None else layer.changes
    out: dict = {
        "note": LIVE_NOTE,
        "live_updated_at": _iso(layer.live_updated_at),
        "observations_updated_at": _iso(layer.observations_updated_at),
        "sigmets_updated_at": _iso(layer.sigmets_updated_at),
        "baseline_at": _iso(changes.baseline_at) if changes else None,
        "baseline_source": changes.baseline_source if changes else None,
        # The pack time: the digest and advisories were written from it.
        "digest_written_at": _iso(_parse_dt(layer.pack_timestamp)) or layer.pack_timestamp,
        "alert_count": changes.alert_count if changes else 0,
        "worsened_count": changes.worsened_count if changes else 0,
        "improved_count": changes.improved_count if changes else 0,
        # The Observed tab's nutshell (#690), word for word: the agent and
        # both apps say the same thing. Null when the tick could not build it.
        "glance": (
            {
                "as_of": _iso(layer.glance.as_of),
                "headline": layer.glance.headline,
                "lines": [{"phase": ln.phase, "text": ln.text} for ln in layer.glance.lines],
                # The flight strip (#816), as the apps show it; dropped by
                # :func:`redact_summary` when position sharing is off.
                "flight": (
                    {"phase": layer.glance.flight.phase, "text": layer.glance.flight.text}
                    if layer.glance.flight is not None else None
                ),
                # The two airport cards (#816, #880), word for word.
                "departure": (
                    {
                        "icao": dep.icao, "metar_text": dep.metar_text, "taf_text": dep.taf_text,
                        "wind_text": dep.wind_text, "folded": dep.folded,
                        # Read by :func:`redact_summary`, which keeps only an
                        # entered take-off's fold under ``none``.
                        "folded_source": dep.folded_source,
                    }
                    if (dep := layer.glance.departure) is not None else None
                ),
                "destination": (
                    {
                        "icao": dest.icao, "metar_text": dest.metar_text, "taf_text": dest.taf_text,
                        "wind_text": dest.wind_text, "cells_text": dest.cells_text,
                    }
                    if (dest := layer.glance.destination) is not None else None
                ),
            }
            if layer.glance is not None else None
        ),
        # The highlight the apps show above the nutshell (#697), word for
        # word, with its own written time: a line carried forward over
        # unchanged ticks is older than the layer. The regeneration gate and
        # the model name stay server-side.
        "highlight": (
            {
                "text": layer.glance.highlight.text,
                "written_at": _iso(layer.glance.highlight.generated_at),
            }
            if layer.glance is not None and layer.glance.highlight is not None else None
        ),
        # Where the tick placed the flight (#760); redacted for non-owners
        # by :func:`redact_summary`.
        "progress": layer.progress.model_dump(mode="json") if layer.progress is not None else None,
    }

    items = list(changes.changes) if changes else []
    # Newest first, then a stable sort on the coarser keys keeps that order
    # within each group.
    items.sort(key=lambda c: c.observed_at.timestamp() if c.observed_at else 0.0, reverse=True)
    items.sort(key=lambda c: (
        _TIER_ORDER.get(c.tier, 9),
        _DIRECTION_ORDER.get(c.direction, 9),
        _ROLE_ORDER.get(c.role, 9),
    ))
    out["changes_total"] = len(items)
    out["changes"] = [
        {
            "tier": c.tier,
            "direction": c.direction,
            "role": c.role,
            "kind": c.kind,
            "icao": c.icao,
            "message": c.message,
            "observed_at": _iso(c.observed_at),
            **({"times_today": c.trail.times_today} if c.trail is not None else {}),
            # §110: a storm row the briefing forecast ("as briefed by GFS").
            **({"briefing_forecast": c.briefing_forecast.words}
               if c.briefing_forecast is not None and c.briefing_forecast.words else {}),
        }
        for c in items[:LIVE_SUMMARY_MAX_CHANGES]
    ]
    cleared = (changes.recently_cleared if changes else None) or []
    out["recently_cleared"] = [
        {"key": c.key, "message": c.message, "cleared_at": _iso(c.cleared_at)}
        for c in cleared[:LIVE_SUMMARY_MAX_CLEARED]
    ]

    sigmets = list(layer.route_sigmets.sigmets) if layer.route_sigmets else []
    new_keys = set(changes.new_sigmets) if changes and changes.new_sigmets is not None else None
    out["sigmets_total"] = len(sigmets)
    # The briefing's own SIGMET fetch failed (#734): its empty list is "not
    # checked". Only set when true, like the MCP's live_unavailable.
    if (briefing_data.get("route_sigmets") or {}).get("fetch_ok") is False:
        out["sigmets_at_briefing_unavailable"] = True
    # No good live fetch yet: the empty list is "not checked" here too.
    if layer.route_sigmets is None:
        out["sigmets_live_unchecked"] = True
    out["sigmets"] = [
        {
            # Same "FIR seq: QUAL HAZARD" label the change messages use, so a
            # change can be matched to its SIGMET.
            "label": _sigmet_label(s),
            "fir_id": s.fir_id,
            "hazard": s.hazard,
            "qualifier": s.qualifier,
            "valid_from": _iso(s.valid_from),
            "valid_to": _iso(s.valid_to),
            "base_ft": s.base_ft,
            "top_ft": s.top_ft,
            "enroute_distance_from_nm": _nm(s.enroute_distance_from_nm),
            "enroute_distance_to_nm": _nm(s.enroute_distance_to_nm),
            # New to the flight since the briefing (its reissue chain did not
            # start there, #689); omitted when not computed.
            **({"new_since_briefing": _sigmet_key_str(s) in new_keys} if new_keys is not None else {}),
        }
        for s in sigmets[:LIVE_SUMMARY_MAX_SIGMETS]
    ]

    route_icaos = [
        (wp or {}).get("icao") for wp in ((briefing_data.get("route") or {}).get("waypoints") or [])
        if isinstance(wp, dict)
    ]
    roles = airport_roles([i for i in route_icaos if i], _alternate_icaos(briefing_data))
    route_obs = layer.route_observations
    airports = []
    for icao, role in sorted(roles.items(), key=lambda kv: _ROLE_ORDER.get(kv[1], 9)):
        # A terminal with no METAR of its own reads its proxy station's
        # (#767): listed under the field, the report under the station's ICAO.
        term = route_obs.terminal(icao) if route_obs is not None else None
        obs = term.metar_row if term is not None else None
        if obs is None or not (obs.has_metar or obs.metar_raw):
            continue
        entry = {
            "icao": term.icao,
            "role": role,
            "metar_time": _iso(obs.metar_time),
            "flight_category": obs.metar_flight_category,
            "metar_raw": obs.metar_raw,
        }
        if term.metar_proxy is not None:
            entry["metar_station"] = obs.icao
            entry["proxy"] = term.metar_proxy.model_dump(mode="json")
            entry["proxy_caption"] = term.caption
        airports.append(entry)
    out["airports"] = airports
    return out


def live_summary(pack_dir: Path | str | None, *, position_sharing: str) -> dict | None:
    """:func:`summarize_live` for this pack's live layer, or None when the
    flight has none for this pack (never invented). Never raises: a live-layer
    problem must not fail a briefing read.

    ``position_sharing`` is what the reader may see (:func:`sharing_for_viewer`),
    required so no caller can forget it; ``full`` for the owner's own
    channels."""
    if not pack_dir:
        return None
    try:
        from weatherbrief.tasks.artifacts import load_briefing

        pack_dir = Path(pack_dir)
        from weatherbrief.tasks.live_trail import trails_for_pack

        layer = live_for_pack(pack_dir)
        if layer is None or layer.live_updated_at is None:
            return None
        briefing = load_briefing(pack_dir) or {}
        return redact_summary(summarize_live(
            layer, briefing, trails_for_pack(pack_dir, layer.changes, briefing_data=briefing),
        ), position_sharing)
    except Exception:
        logger.warning("Live summary failed for %s", pack_dir, exc_info=True)
        return None
