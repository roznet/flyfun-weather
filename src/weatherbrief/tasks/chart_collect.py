"""Scheduled surface-chart collector and chart-cache retention (#1116).

The DWD, Met Office and Météo-France charts used to be fetched only by
briefings, and every source serves just its latest chart, so a cycle no
briefing asked for was lost for good. The collector asks every source on a
30-minute tick, whatever the briefing traffic:

  - DWD: ``refresh_charts_if_due`` (most ticks send nothing);
  - Met Office: ``refresh_charts_if_due`` (index read only when a run is due);
  - Météo-France TEMSI: ``refresh_charts`` every tick, since AEROWEB offers
    only the current 1-2 validities and a missed 3 h slot is gone. Two small
    CARTES queries; an image is fetched only when its ``date_run`` changes.

Fronts: each DWD and Met Office chart's drawn fronts are then traced to a GeoJSON beside it
(``fetch/chart_fronts.py``), whoever fetched the chart. Here and not in the
refresh, which briefings wait for.

Retention: with ``WB_CHARTS_KEEP_GB`` set, :func:`enforce_chart_retention`
keeps the newest cycles of all three sources within that budget (each keeping
its old count minimum); unset, it keeps today's behaviour (count eviction on
refresh, DWD cycles wiped at 14 days).
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass, field
from pathlib import Path

from weatherbrief.fetch.chart_cache import ChartCache, charts_budget_bytes, enforce_budget

logger = logging.getLogger(__name__)

COLLECT_ENV = "WB_CHART_COLLECT"
# Charts traced per tick and source: a day's new charts and then some, while a first run
# over the cached cycles is spread out (1-2 s of CPU each).
_TRACE_PER_TICK = 12
# Backstop for DWD cycles when no budget is set (the pre-#1116 behaviour).
_DWD_MAX_AGE_HOURS_WITHOUT_BUDGET = 14 * 24


def collect_enabled() -> bool:
    """``WB_CHART_COLLECT``: on by default in prod, off by default in dev, so
    a dev server or worktree doesn't poll three chart providers every 30 min."""
    from flyfun_common.auth import is_dev_mode

    default = "false" if is_dev_mode() else "true"
    return os.environ.get(COLLECT_ENV, default).strip().lower() in ("1", "true", "yes", "on")


def chart_caches() -> tuple[ChartCache, ...]:
    """The shared cache of every chart source, DWD first."""
    from weatherbrief.fetch import dwd_charts, meteofrance_charts, metoffice_charts

    return (dwd_charts._cache, metoffice_charts._cache, meteofrance_charts._cache)


@dataclass
class CollectResult:
    """What one collector tick did, for the log line."""

    fetched: dict[str, list[str]] = field(default_factory=dict)
    errors: dict[str, str] = field(default_factory=dict)
    evicted: dict[str, list[str]] = field(default_factory=dict)
    traced: list[str] = field(default_factory=list)

    @property
    def changed(self) -> bool:
        return bool(self.fetched or self.errors or self.evicted or self.traced)

    def summary(self) -> str:
        parts = [f"{src} fetched {', '.join(ids)}" for src, ids in self.fetched.items()]
        parts += [f"{src} failed: {err}" for src, err in self.errors.items()]
        parts += [f"{src} evicted {len(names)}" for src, names in self.evicted.items()]
        if self.traced:
            parts.append(f"fronts traced on {len(self.traced)} charts")
        return "; ".join(parts) or "nothing new"


def collect_once(data_dir: Path) -> CollectResult:
    """One collector tick: ask each source if due, then apply the budget.

    Each source is isolated: one raising or failing never stops the others.
    """
    from weatherbrief.fetch import dwd_charts, meteofrance_charts, metoffice_charts

    result = CollectResult()
    steps = [
        ("dwd", lambda: dwd_charts.refresh_charts_if_due(data_dir)),
        ("metoffice", lambda: metoffice_charts.refresh_charts_if_due(data_dir)),
    ]
    if meteofrance_charts.enabled():  # no access code, no source (dev)
        steps.append(("meteofrance", lambda: meteofrance_charts.refresh_charts(data_dir)))

    for slug, step in steps:
        try:
            report = step()
        except Exception as e:  # noqa: BLE001 — one source must not stop the others
            logger.warning("Chart collect: %s raised", slug, exc_info=True)
            result.errors[slug] = str(e) or type(e).__name__
            continue
        if report.charts_refreshed:
            result.fetched[slug] = list(report.charts_refreshed)
        if report.error:
            result.errors[slug] = report.error
        elif report.charts_failed:
            result.errors[slug] = f"charts failed: {', '.join(report.charts_failed)}"

    try:
        from weatherbrief.fetch import chart_fronts

        for slug in chart_fronts.SOURCES:
            done = chart_fronts.trace_missing(data_dir, slug, limit=_TRACE_PER_TICK)
            result.traced += [f"{slug}/{name}" for name in done]
    except Exception:  # noqa: BLE001 — never at the expense of the charts themselves
        logger.warning("Chart collect: tracing fronts raised", exc_info=True)

    budget = charts_budget_bytes()
    if budget is not None and result.fetched:
        result.evicted = enforce_budget(data_dir, chart_caches(), budget)
    return result


def enforce_chart_retention(data_dir: Path) -> dict[str, list[str]]:
    """The daily retention pass for the chart caches.

    Budget set: :func:`enforce_budget` across all sources (no age limit, so a
    briefing keeps its pinned charts as long as the budget holds them).
    Unset: the pre-#1116 backstop, DWD cycles older than 14 days.
    """
    budget = charts_budget_bytes()
    if budget is not None:
        return enforce_budget(data_dir, chart_caches(), budget)

    from weatherbrief.fetch.dwd_charts import evict_cycles_older_than

    evicted = evict_cycles_older_than(data_dir, max_age_hours=_DWD_MAX_AGE_HOURS_WITHOUT_BUDGET)
    return {"dwd": evicted} if evicted else {}
