"""Was it forecast? Observed weather against the briefing's forecast (#792).

Pure: reads a pack's forecast lane (``forecast_lane.json``, see
``tasks/live_recap.forecast_lane_summary``) and answers for one place along
the route which models had forecast convection there. The live layer uses it
so a radar storm the briefing forecast is no longer counted as "worse than
the briefing" (§110); the debrief records of #792 build on the same rules.

Rules (meteorology-decisions §110, #791 option B):

- **Forecast convection** at a place = a model's ``convective`` advisory
  ribbon is AMBER or RED somewhere within ``ALONG_TOLERANCE_NM`` along the
  route. The ribbon is the per-point convective risk at or above the
  advisory's ``min_risk`` (MODERATE by default), so this is the "risk ≥
  MODERATE" of #791 without a new lane field.
- **Graded** = the model's ribbon is not UNAVAILABLE somewhere in that window.
  A model that did not grade the place is neither for nor against.
- **Unknown** (``None``) when the lane is missing, has no convective
  advisory, or no model graded the place: never read as "not forecast".
- **Majority** = more than half of the models that graded the place. Under a
  majority the words name the models ("as briefed by GFS and ICON"), so one
  model out of four is not passed off as the briefing's view (owner,
  2026-12-29).
"""

from __future__ import annotations

from dataclasses import dataclass

#: Bump when a rule here changes what an old record would say (#792).
RULES_VERSION = "1"
#: ± along the route around the observed place (#791 option B).
ALONG_TOLERANCE_NM = 10.0
CONVECTIVE_ADVISORY = "convective"
_FORECAST = frozenset({"amber", "red"})
_UNAVAILABLE = "unavailable"


@dataclass(frozen=True)
class ForecastAt:
    """Which models forecast it at one place, out of those that graded it."""

    models: tuple[str, ...]
    graded: tuple[str, ...]

    @property
    def forecast(self) -> bool:
        return bool(self.models)

    @property
    def majority(self) -> bool:
        return 2 * len(self.models) > len(self.graded)


def _advisory(lane: dict | None, advisory_id: str) -> dict | None:
    for adv in (lane or {}).get("advisories") or []:
        if adv.get("advisory_id") == advisory_id:
            return adv
    return None


def _overlaps(band, lo: float, hi: float) -> bool:
    try:
        b_from, b_to = float(band[0]), float(band[1])
    except (TypeError, ValueError, IndexError):
        return False
    return b_from <= hi and b_to >= lo


def forecast_at(
    lane: dict | None,
    along_from_nm: float,
    along_to_nm: float | None = None,
    *,
    advisory_id: str = CONVECTIVE_ADVISORY,
    tolerance_nm: float = ALONG_TOLERANCE_NM,
) -> ForecastAt | None:
    """The models whose ``advisory_id`` ribbon is AMBER/RED within
    ``tolerance_nm`` of ``[along_from_nm, along_to_nm]``. None = unknown."""
    adv = _advisory(lane, advisory_id)
    if adv is None:
        return None
    hi_in = along_from_nm if along_to_nm is None else along_to_nm
    lo, hi = min(along_from_nm, hi_in) - tolerance_nm, max(along_from_nm, hi_in) + tolerance_nm
    models: list[str] = []
    graded: list[str] = []
    for pm in adv.get("per_model") or []:
        name = pm.get("model")
        if not name:
            continue
        near = [b for b in pm.get("ribbon") or [] if _overlaps(b, lo, hi)]
        if not any(len(b) > 2 and b[2] != _UNAVAILABLE for b in near):
            continue
        graded.append(name)
        if any(len(b) > 2 and b[2] in _FORECAST for b in near):
            models.append(name)
    if not graded:
        return None
    return ForecastAt(models=tuple(models), graded=tuple(graded))


def combine(parts: list[ForecastAt | None]) -> ForecastAt | None:
    """One answer for several observations (a storm cluster): forecast only
    by the models that had every part. A cluster no single model had whole
    (GFS one storm, ICON the other) reads as not forecast: "as briefed by GFS
    and ICON" would name a model that missed part of it. Unknown when any
    part is unknown or there is none."""
    if not parts or any(p is None for p in parts):
        return None
    models = set(parts[0].models)  # type: ignore[union-attr]
    graded: set[str] = set()
    for p in parts:
        models &= set(p.models)  # type: ignore[union-attr]
        graded |= set(p.graded)  # type: ignore[union-attr]
    return ForecastAt(models=tuple(sorted(models)), graded=tuple(sorted(graded)))


def _labels(models) -> list[str]:
    from weatherbrief.fetch.variables import model_short_label

    return [model_short_label(m) for m in models]


def _and(words: list[str]) -> str:
    return words[0] if len(words) == 1 else ", ".join(words[:-1]) + " and " + words[-1]


def as_briefed_words(fa: ForecastAt | None) -> str | None:
    """"as briefed" / "as briefed by GFS and ICON"; None when not forecast
    or unknown."""
    if fa is None or not fa.forecast:
        return None
    if fa.majority:
        return "as briefed"
    return "as briefed by " + _and(_labels(fa.models))


# --- Verification records (#792 step 2) ---------------------------------------
#
# One record per route bin × domain × model, written once at window close from
# the debrief report's own inputs (its strip and airports), so the records and
# the pilot's report never disagree on what was observed. Raw values go in
# ``raw`` so a later rules version can re-score without the pack.

#: Outcomes. ``as_forecast`` covers both a hit and a correct negative: the
#: record's ``forecast`` and ``observed`` columns tell them apart.
AS_FORECAST = "as_forecast"
NOT_FORECAST = "not_forecast"  # observed, no forecast (a miss)
# Convection: forecast, not observed (a false alarm). Airports: the METAR was
# better than the TAF. Never tally ``outcome`` across domains.
BETTER = "better"
WORSE = "worse"                # airports: worse than all the TAF allowed
UNVERIFIABLE = "unverifiable"  # nothing observed to compare with: never "clear"

#: The model column of the row that reads the briefing as a whole: forecast
#: when any graded model had it (the live rule, §110).
ANY_MODEL = "any"
#: The model column of an airport row: the TAF the pilot had.
TAF = "taf"

#: The strip's observed classes (``debriefs.report.observed_class``) that are
#: an observation at all, and the one that is the convective event of #791
#: option B (a 41 dBZ core or lightning in the 10 NM disc).
_OBSERVED_KNOWN = frozenset({"heavy", "rain", "clear"})
_OBSERVED_EVENT = "heavy"


def _outcome(forecast: bool, observed: bool) -> str:
    if forecast and observed:
        return AS_FORECAST
    if forecast:
        return BETTER
    if observed:
        return NOT_FORECAST
    return AS_FORECAST


def convection_records(strip: list[dict], lane: dict | None) -> list[dict]:
    """Records for the ``convection`` domain, one per strip bin and model
    that graded it plus one ``any`` row. Without a lane (or no model graded a
    bin) the bin gets a single ``any`` row with forecast ``unknown``."""
    out: list[dict] = []
    for seg in strip:
        lo, hi = seg.get("from_nm"), seg.get("to_nm")
        if lo is None or hi is None:
            continue
        obs = seg.get("observed")
        known = obs in _OBSERVED_KNOWN
        event = obs == _OBSERVED_EVENT
        raw = {k: seg.get(k) for k in ("observed", "radar_max_dbz", "on_track", "radar_track_dbz", "lightning")}
        fa = forecast_at(lane, lo, hi)
        base = {"domain": "convection", "from_nm": lo, "to_nm": hi, "place": None, "at": seg.get("at")}
        if fa is None:
            out.append({**base, "model": ANY_MODEL, "forecast": "unknown", "observed": obs or "unknown",
                        "outcome": UNVERIFIABLE, "raw": raw})
            continue
        rows = [(m, m in fa.models) for m in fa.graded] + [(ANY_MODEL, fa.forecast)]
        for model, forecast in rows:
            out.append({
                **base, "model": model,
                "forecast": "convection" if forecast else "none",
                "observed": obs or "unknown",
                "outcome": _outcome(forecast, event) if known else UNVERIFIABLE,
                "raw": {**raw, "models_graded": list(fa.graded), "models_forecast": list(fa.models)}
                if model == ANY_MODEL else raw,
            })
    return out


_AIRPORT_OUTCOME = {"within": AS_FORECAST, "worse": WORSE, "better": BETTER}


def airport_records(airports: list[dict], route_nm: float | None) -> list[dict]:
    """Records for the ``airport_category`` domain: the departure and
    arrival METAR at the flight's time against the TAF the pilot had, as the
    report matched them (``debriefs.report.airport_at``)."""
    out: list[dict] = []
    for a in airports:
        role = a.get("role")
        along = 0.0 if role == "departure" else route_nm
        taf = a.get("taf_category")
        if a.get("taf_temporary_category"):
            taf = f"{taf}/{a.get('taf_temporary_type') or 'TEMPO'} {a['taf_temporary_category']}"
        out.append({
            "domain": "airport_category", "model": TAF, "from_nm": along, "to_nm": None,
            "place": a.get("icao"), "at": a.get("at"),
            "forecast": taf or "unknown", "observed": a.get("metar_category") or "unknown",
            "outcome": _AIRPORT_OUTCOME.get(a.get("match"), UNVERIFIABLE),
            "raw": {k: a.get(k) for k in ("role", "metar_raw", "metar_time", "taf_issued_at", "taf_category",
                                          "taf_temporary_category", "taf_temporary_type", "metar_station",
                                          "taf_station", "match")},
        })
    return out


def records_from_report(report: dict, lane: dict | None) -> list[dict]:
    """Every record for one flight, from its debrief report. None of them
    when the report has no observations (status other than ``ok``)."""
    if report.get("status") != "ok":
        return []
    return (convection_records(report.get("strip") or [], lane)
            + airport_records(report.get("airports") or [], report.get("route_nm")))
