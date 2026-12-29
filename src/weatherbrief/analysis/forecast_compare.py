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
    when every part was; the models that had all of them. Unknown when any
    part is unknown or there is none."""
    if not parts or any(p is None for p in parts):
        return None
    if not all(p.forecast for p in parts):  # type: ignore[union-attr]
        graded = sorted(set().union(*(p.graded for p in parts)))  # type: ignore[union-attr]
        return ForecastAt(models=(), graded=tuple(graded))
    models = set(parts[0].models)  # type: ignore[union-attr]
    graded = set(parts[0].graded)  # type: ignore[union-attr]
    for p in parts[1:]:
        models &= set(p.models)  # type: ignore[union-attr]
        graded |= set(p.graded)  # type: ignore[union-attr]
    if not models:
        # Each part had a model, never the same one: forecast, but by no one
        # model throughout. Credit the models that had any part.
        models = set().union(*(p.models for p in parts))  # type: ignore[union-attr]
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
