"""Forecast vs observed records along each flight (#792): write and read.

Written once per flight at window close (``tasks/debrief_close.close_flight``)
from the debrief report; read by ``verify debrief-score``.
"""

from __future__ import annotations

import json
import logging
from datetime import datetime, timezone

from sqlalchemy import delete
from sqlalchemy.orm import Session

from weatherbrief.analysis.forecast_compare import RULES_VERSION, records_from_report
from weatherbrief.db.models import FlightForecastRecordRow

logger = logging.getLogger(__name__)


def _utc(value) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        dt = value
    else:
        try:
            dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        except ValueError:
            return None
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)


def _pack_time(pack_timestamp) -> datetime | None:
    """A pack timestamp as ISO ("…T10:00:00+00:00") or as its directory name
    ("…T10-00-00")."""
    dt = _utc(pack_timestamp)
    if dt is None and isinstance(pack_timestamp, str) and "T" in pack_timestamp:
        day, _, clock = pack_timestamp.partition("T")
        dt = _utc(f"{day}T{clock[:8].replace('-', ':')}")
    return dt


def write_records(db: Session, flight_id: str, report: dict, lane: dict | None, now: datetime) -> int:
    """Replace the flight's records with those of ``report``; returns how
    many. The caller commits."""
    rows = records_from_report(report, lane)
    pack = report.get("forecast_pack")
    pack_at = _pack_time(pack)
    db.execute(delete(FlightForecastRecordRow).where(FlightForecastRecordRow.flight_id == flight_id))
    for r in rows:
        at = _utc(r.get("at"))
        db.add(FlightForecastRecordRow(
            flight_id=flight_id,
            built_at=now,
            rules_version=RULES_VERSION,
            domain=r["domain"],
            model=r["model"],
            from_nm=r.get("from_nm"),
            to_nm=r.get("to_nm"),
            place=r.get("place"),
            at=at,
            pack_timestamp=str(pack) if pack else None,
            lead_h=round((at - pack_at).total_seconds() / 3600, 2) if at and pack_at else None,
            time_base=report.get("time_base"),
            cancelled=bool(report.get("cancelled")),
            forecast=str(r["forecast"])[:32],
            observed=str(r["observed"])[:32],
            outcome=r["outcome"],
            raw_json=json.dumps(r.get("raw"), default=str, separators=(",", ":")),
        ))
    return len(rows)
