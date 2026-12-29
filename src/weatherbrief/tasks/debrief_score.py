"""``verify debrief-score``: the forecast scored against what flights saw (#792).

Reads ``flight_forecast_records`` (written at window close) and
``flight_debrief_answers`` (the pilots' one-tap answers) and tallies them.
The pilot's decision is joined from ``flight_debriefs`` at query time, since
it is often given after the records were written.

Convection, per model: hits (forecast and seen), misses (seen, not
forecast), false alarms (forecast, not seen), correct negatives, and bins with
nothing observed (unverifiable). POD = hits / (hits + misses), FAR = false
alarms / (hits + false alarms). Airports: the METAR at the flight's time
within / worse / better than the TAF the pilot had. Answers: each answer
against each model's severity at the question's stretch.

A first view only (owner, 2026-12-29: a command now, an admin page after about
50 flights). Bins on one flight are not independent: read the flight count
next to every rate.
"""

from __future__ import annotations

import json
from collections import Counter, defaultdict
from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from weatherbrief.db.models import FlightDebriefAnswerRow, FlightDebriefRow, FlightForecastRecordRow


def _aware(dt: datetime) -> datetime:
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt


def _rate(num: int, den: int) -> float | None:
    return round(num / den, 3) if den else None


def score(db: Session, *, since: datetime | None = None, until: datetime | None = None,
          include_cancelled: bool = True, time_base: str | None = None) -> dict:
    """The tallies as one dict (printable, testable)."""
    stmt = select(FlightForecastRecordRow, FlightDebriefRow.decision).outerjoin(
        FlightDebriefRow, FlightDebriefRow.flight_id == FlightForecastRecordRow.flight_id)
    if since is not None:
        stmt = stmt.where(FlightForecastRecordRow.built_at >= since)
    if until is not None:
        stmt = stmt.where(FlightForecastRecordRow.built_at < until)
    if time_base is not None:
        stmt = stmt.where(FlightForecastRecordRow.time_base == time_base)

    flights: set[str] = set()
    per_flight: Counter = Counter()
    conv: dict[str, Counter] = defaultdict(Counter)
    conv_flights: dict[str, set] = defaultdict(set)
    airports: Counter = Counter()
    decisions: Counter = Counter()
    seen_decision: set[str] = set()
    for rec, decision in db.execute(stmt).all():
        cancelled = rec.cancelled or decision in ("cancelled", "monitoring")
        if cancelled and not include_cancelled:
            continue
        flights.add(rec.flight_id)
        per_flight[rec.flight_id] += 1
        if rec.flight_id not in seen_decision:
            seen_decision.add(rec.flight_id)
            decisions[decision or ("cancelled" if rec.cancelled else "no_debrief")] += 1
        if rec.domain == "convection":
            c = conv[rec.model]
            conv_flights[rec.model].add(rec.flight_id)
            if rec.outcome == "unverifiable":
                c["unverifiable"] += 1
            elif rec.forecast == "convection":
                c["hit" if rec.observed == "heavy" else "false_alarm"] += 1
            else:
                c["miss" if rec.observed == "heavy" else "correct_negative"] += 1
        elif rec.domain == "airport_category":
            airports[rec.outcome] += 1

    convection = {}
    for model, c in sorted(conv.items()):
        convection[model] = {
            **{k: c[k] for k in ("hit", "miss", "false_alarm", "correct_negative", "unverifiable")},
            "flights": len(conv_flights[model]),
            "pod": _rate(c["hit"], c["hit"] + c["miss"]),
            "far": _rate(c["false_alarm"], c["hit"] + c["false_alarm"]),
        }

    answers: dict[str, dict] = {}
    # Answers follow the same flight set as the records when a flight filter
    # is set (--flown-only, --time-base): a flight with no records under
    # those flags has no answers either.
    filtered = not include_cancelled or time_base is not None
    for row in db.execute(select(FlightDebriefAnswerRow)).scalars().all():
        if filtered and row.flight_id not in flights:
            continue
        if since is not None and row.answered_at is not None and _aware(row.answered_at) < _aware(since):
            continue
        if until is not None and row.answered_at is not None and _aware(row.answered_at) >= _aware(until):
            continue
        a = answers.setdefault(row.kind, {"answers": Counter(), "by_model": defaultdict(Counter)})
        a["answers"][row.answer] += 1
        try:
            forecast = json.loads(row.forecast_json or "{}") or {}
        except ValueError:
            forecast = {}
        for model, f in forecast.items():
            sev = (f or {}).get("severity") or "unknown"
            a["by_model"][model][f"{sev}->{row.answer}"] += 1

    rows = sum(per_flight.values())
    return {
        "flights": len(flights),
        "rows": rows,
        "rows_per_flight_max": max(per_flight.values()) if per_flight else 0,
        "decisions": dict(decisions),
        "convection": convection,
        "airports": dict(airports),
        "answers": {k: {"answers": dict(v["answers"]), "by_model": {m: dict(c) for m, c in v["by_model"].items()}}
                    for k, v in sorted(answers.items())},
    }


def format_score(s: dict) -> str:
    """The tallies as a few plain tables."""
    lines = [f"{s['flights']} flight(s), {s['rows']} record row(s) (max {s['rows_per_flight_max']} on one flight)",
             "Decisions: " + (", ".join(f"{k} {v}" for k, v in sorted(s["decisions"].items())) or "none"), ""]
    lines.append("Convection (41 dBZ or lightning within 10 NM; forecast = AMBER/RED within 10 NM)")
    lines.append("Counts are 10 NM bins pooled over flights: read the flights column beside every rate.")
    lines.append(f"{'model':<8}{'flights':>8}{'hit':>6}{'miss':>6}{'f.al':>6}{'c.neg':>7}{'unver':>7}{'POD':>7}{'FAR':>7}")
    for m, c in s["convection"].items():
        pod = "-" if c["pod"] is None else f"{c['pod']:.2f}"
        far = "-" if c["far"] is None else f"{c['far']:.2f}"
        lines.append(f"{m:<8}{c['flights']:>8}{c['hit']:>6}{c['miss']:>6}{c['false_alarm']:>6}"
                     f"{c['correct_negative']:>7}{c['unverifiable']:>7}{pod:>7}{far:>7}")
    lines += ["", "Airports (METAR at your time vs the TAF you had): "
              + (", ".join(f"{k} {v}" for k, v in sorted(s["airports"].items())) or "none"), ""]
    lines.append("Pilot answers")
    if not s["answers"]:
        lines.append("  none")
    for kind, a in s["answers"].items():
        lines.append(f"  {kind}: " + ", ".join(f"{k} {v}" for k, v in sorted(a["answers"].items())))
        for model, c in sorted(a["by_model"].items()):
            lines.append(f"    {model}: " + ", ".join(f"{k} {v}" for k, v in sorted(c.items())))
    return "\n".join(lines)
