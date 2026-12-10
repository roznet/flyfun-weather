"""Query functions for the unified admin daily digest.

Gathers user, flight, briefing, cost, performance, donation, and
flight-debrief stats for a given time period.
"""

from __future__ import annotations

import json
import logging
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

from sqlalchemy import case, func, select
from sqlalchemy.exc import OperationalError, ProgrammingError
from sqlalchemy.orm import Session

from flyfun_common.auth import signup_activity
from flyfun_common.db.models import CostLedgerRow, DonationRow, UserRow
from weatherbrief.db.models import (
    BriefingUsageRow,
    FeedbackRow,
    FlightDebriefRow,
    FlightRow,
)
from weatherbrief.debriefs.taxonomy import Decision, OutcomeValue
from weatherbrief.models.verification import (
    AdminDigestData,
    DebriefInfo,
    DebriefsSectionData,
    DonationInfo,
    DonationsSectionData,
    EdgeBanInfo,
    EdgeBansSectionData,
    FlightsBriefingsSectionData,
    NewUserInfo,
    PerformanceSectionData,
    RatingCount,
    SignupGroupInfo,
    SignupsSectionData,
    UsersSectionData,
)
from weatherbrief import paths

logger = logging.getLogger(__name__)

_RECENT_DEBRIEF_LIMIT = 5

_SERVICE = "flyfun-weather"

# Fixed activity windows for the users / flights tables, ending at the send.
_DAY = timedelta(hours=24)
_WEEK = timedelta(days=7)

# Caddy autoban state dir (shared-infra/caddy/autoban.py), mounted read-only
# into the container; autoban appends one JSON line per ban to bans.jsonl.
_AUTOBAN_DIR_DEFAULT = "/app/autoban"
_BAN_LOG_NAME = "bans.jsonl"

# Thumb-rating targets, in display order.
_RATING_TARGETS = ("digest", "live_highlight")


# ---------------------------------------------------------------------------
# Section builders
# ---------------------------------------------------------------------------


def _get_users_section(db: Session, since: datetime, until: datetime) -> UsersSectionData:
    """User stats: new signups, active, total."""
    # New users in period
    new_rows = db.execute(
        select(UserRow.email, UserRow.display_name).where(
            UserRow.created_at.between(since, until),
        )
    ).all()

    # Active users: distinct user_ids with briefing usage in period
    active_count = db.execute(
        select(func.count(func.distinct(BriefingUsageRow.user_id))).where(
            BriefingUsageRow.timestamp.between(since, until),
        )
    ).scalar() or 0

    # Total registered users
    total_count = db.execute(select(func.count(UserRow.id))).scalar() or 0

    return UsersSectionData(
        new_users=[
            NewUserInfo(email=email, display_name=name or "")
            for email, name in new_rows
        ],
        new_user_count=len(new_rows),
        active_user_count=active_count,
        total_user_count=total_count,
    )


def _get_signups_section(db: Session, since: datetime, until: datetime) -> SignupsSectionData:
    """Signup watch (#1065), from flyfun-common's signup log."""
    try:
        act = signup_activity(db, since, until)
    except (OperationalError, ProgrammingError):
        # signup_events missing (migration not run) must not kill the digest;
        # any other error propagates like the digest's other sections.
        logger.error("Signup activity unavailable for the digest", exc_info=True)
        db.rollback()
        # Shown as "not available", so it never reads as "no signups".
        return SignupsSectionData(available=False)

    def groups(gs):
        return [SignupGroupInfo(key=g.key, created=g.created, refused=g.refused) for g in gs]

    return SignupsSectionData(
        by_ip=groups(act.by_ip),
        by_domain=groups(act.by_domain),
        scripted=act.scripted,
        refused_count=act.refused_count,
    )


def _get_flights_briefings_section(
    db: Session, since: datetime, until: datetime,
) -> FlightsBriefingsSectionData:
    """Flight and briefing stats for the period."""
    # New flights
    new_flights = db.execute(
        select(func.count(FlightRow.id)).where(
            FlightRow.created_at.between(since, until),
        )
    ).scalar() or 0

    # Briefing counts by trigger type
    usage_rows = db.execute(
        select(
            func.count(BriefingUsageRow.id),
            func.sum(case(
                (BriefingUsageRow.triggered_by == "scheduler", 1),
                else_=0,
            )),
            func.sum(case(
                (BriefingUsageRow.gramet_fetched.is_(True), 1),
                else_=0,
            )),
            func.sum(case(
                (BriefingUsageRow.llm_digest.is_(True), 1),
                else_=0,
            )),
        ).where(BriefingUsageRow.timestamp.between(since, until))
    ).one()

    total_briefings = usage_rows[0] or 0
    auto_briefings = int(usage_rows[1] or 0)
    manual_briefings = total_briefings - auto_briefings
    gramet_count = int(usage_rows[2] or 0)
    digest_count = int(usage_rows[3] or 0)

    # Flights with single vs multiple briefings in period
    flight_pack_counts = db.execute(
        select(
            BriefingUsageRow.flight_id,
            func.count(BriefingUsageRow.id).label("pack_count"),
        )
        .where(
            BriefingUsageRow.timestamp.between(since, until),
            BriefingUsageRow.flight_id != "",
        )
        .group_by(BriefingUsageRow.flight_id)
    ).all()

    single = sum(1 for _, cnt in flight_pack_counts if cnt == 1)
    refreshed = sum(1 for _, cnt in flight_pack_counts if cnt > 1)

    return FlightsBriefingsSectionData(
        new_flights=new_flights,
        total_briefings=total_briefings,
        manual_briefings=manual_briefings,
        auto_briefings=auto_briefings,
        flights_single_briefing=single,
        flights_refreshed=refreshed,
        gramet_count=gramet_count,
        digest_count=digest_count,
    )


def _get_performance_section(
    db: Session, since: datetime, until: datetime,
) -> PerformanceSectionData:
    """Cost, tokens, disk, and pipeline performance."""
    # Cost
    total_cost = db.execute(
        select(func.coalesce(func.sum(CostLedgerRow.cost), 0.0)).where(
            CostLedgerRow.service == _SERVICE,
            CostLedgerRow.created_at.between(since, until),
        )
    ).scalar() or 0.0

    # Tokens and performance from BriefingUsageRow
    perf_row = db.execute(
        select(
            func.coalesce(func.sum(BriefingUsageRow.llm_input_tokens), 0),
            func.coalesce(func.sum(BriefingUsageRow.llm_output_tokens), 0),
            func.avg(BriefingUsageRow.elapsed_seconds),
            func.avg(BriefingUsageRow.queue_wait_seconds),
            func.count(BriefingUsageRow.id),
        ).where(BriefingUsageRow.timestamp.between(since, until))
    ).one()

    avg_elapsed = round(perf_row[2], 2) if perf_row[2] is not None else None
    avg_queue = round(perf_row[3], 2) if perf_row[3] is not None else None

    # Disk usage
    data_dir = paths.data_dir()
    packs_dir = data_dir / "packs"
    total_disk = 0
    if packs_dir.is_dir():
        for dirpath, _dirnames, filenames in os.walk(packs_dir):
            for f in filenames:
                try:
                    total_disk += os.path.getsize(os.path.join(dirpath, f))
                except OSError:
                    pass

    return PerformanceSectionData(
        total_cost_usd=float(total_cost),
        total_llm_input_tokens=int(perf_row[0]),
        total_llm_output_tokens=int(perf_row[1]),
        total_disk_bytes=total_disk,
        avg_elapsed_seconds=avg_elapsed,
        avg_queue_wait_seconds=avg_queue,
        briefing_count_for_perf=int(perf_row[4]),
    )


def _get_donations_section(
    db: Session, since: datetime, until: datetime,
) -> DonationsSectionData:
    """Donations received in the period (succeeded only, refunds excluded)."""
    rows = db.execute(
        select(DonationRow)
        .where(
            DonationRow.service == _SERVICE,
            DonationRow.status == "succeeded",
            DonationRow.created_at.between(since, until),
        )
        .order_by(DonationRow.created_at.desc())
    ).scalars().all()

    # Resolve donor emails for attributed donations in one query.
    user_ids = {r.user_id for r in rows if r.user_id}
    emails: dict[str, str] = {}
    if user_ids:
        emails = dict(
            db.execute(
                select(UserRow.id, UserRow.email).where(UserRow.id.in_(user_ids))
            ).all()
        )

    donations = [
        DonationInfo(
            amount_usd=float(r.amount_usd),
            amount=float(r.amount),
            currency=r.currency,
            recurring=bool(r.recurring),
            donor=emails.get(r.user_id, "") if r.user_id else "anonymous",
        )
        for r in rows
    ]

    return DonationsSectionData(
        count=len(donations),
        total_usd=sum(d.amount_usd for d in donations),
        donations=donations,
    )


def _debrief_summary(row: FlightDebriefRow) -> str:
    """One-line reason summary: cancel reasons, or the categories that went worse."""
    if row.decision == Decision.CANCELLED.value and row.reasons_json:
        tags = json.loads(row.reasons_json)
        return ", ".join(tags) if tags else ""
    if row.decision == Decision.FLOWN.value and row.outcomes_json:
        outcomes = json.loads(row.outcomes_json)
        worse = [k for k, v in outcomes.items() if v == OutcomeValue.WORSE.value]
        better = [k for k, v in outcomes.items() if v == OutcomeValue.BETTER.value]
        bits = []
        if worse:
            bits.append("worse: " + ", ".join(worse))
        if better:
            bits.append("better: " + ", ".join(better))
        return " · ".join(bits) if bits else "as forecast"
    return ""


def _get_edge_bans_section(since: datetime, until: datetime) -> EdgeBansSectionData:
    """IPs the edge autoban blocked in the window, one entry per IP.

    An IP banned twice (first offence, then the 24h repeat) is merged: earliest
    ban time, longest ban, the latest record's counts and sites.
    """
    log = Path(os.environ.get("AUTOBAN_DIR", _AUTOBAN_DIR_DEFAULT).strip()) / _BAN_LOG_NAME
    # autoban rewrites the file every 5 min, so a missing file means the
    # directory is not mounted (or autoban is not running), never "no bans".
    if not log.is_file():
        return EdgeBansSectionData(available=False)
    lo, hi = since.timestamp(), until.timestamp()
    by_ip: dict[str, EdgeBanInfo] = {}
    try:
        lines = log.read_text().splitlines()
    except OSError:
        logger.warning("Could not read %s", log, exc_info=True)
        return EdgeBansSectionData(available=False)
    for line in lines:
        try:
            rec = json.loads(line)
            ts, ip = float(rec["ts"]), str(rec["ip"])
        except (ValueError, KeyError, TypeError):
            continue
        if not lo <= ts <= hi:
            continue
        at = datetime.fromtimestamp(ts, tz=timezone.utc)
        hours = int(rec.get("hours") or 0)
        prev = by_ip.get(ip)
        by_ip[ip] = EdgeBanInfo(
            ip=ip,
            first_banned_at=min(at, prev.first_banned_at) if prev else at,
            hours=max(hours, prev.hours) if prev else hours,
            requests=int(rec.get("requests") or 0),
            errors=int(rec.get("errors") or 0),
            repeat=bool(rec.get("repeat")) or (prev.repeat if prev else False),
            sites={str(k): int(v) for k, v in (rec.get("sites") or {}).items()},
        )
    bans = sorted(by_ip.values(), key=lambda b: b.first_banned_at, reverse=True)
    return EdgeBansSectionData(available=True, bans=bans)


def _get_debriefs_section(
    db: Session, since: datetime, until: datetime,
) -> DebriefsSectionData:
    """Flight debriefs filed in the period: counts by decision + last 5 with
    reasons, plus the thumb ratings received in the same period."""
    rows = db.execute(
        select(FlightDebriefRow, FlightRow.route_name)
        .join(FlightRow, FlightDebriefRow.flight_id == FlightRow.id)
        .where(FlightDebriefRow.created_at.between(since, until))
        .order_by(FlightDebriefRow.created_at.desc())
    ).all()

    rating_rows = db.execute(
        select(FeedbackRow.target, FeedbackRow.sentiment, func.count(FeedbackRow.id))
        .where(
            FeedbackRow.target.in_(_RATING_TARGETS),
            FeedbackRow.sentiment.in_(("up", "down")),
            FeedbackRow.created_at.between(since, until),
        )
        .group_by(FeedbackRow.target, FeedbackRow.sentiment)
    ).all()
    counts = {(t, s_): n for t, s_, n in rating_rows}
    ratings = [
        RatingCount(
            target=t, up=counts.get((t, "up"), 0), down=counts.get((t, "down"), 0),
        )
        for t in _RATING_TARGETS
    ]

    flown = sum(1 for d, _ in rows if d.decision == Decision.FLOWN.value)
    cancelled = sum(1 for d, _ in rows if d.decision == Decision.CANCELLED.value)
    monitoring = sum(1 for d, _ in rows if d.decision == Decision.MONITORING.value)

    recent = [
        DebriefInfo(
            route_name=route_name or "(unnamed)",
            decision=d.decision,
            summary=_debrief_summary(d),
            note=d.note or "",
        )
        for d, route_name in rows[:_RECENT_DEBRIEF_LIMIT]
    ]

    return DebriefsSectionData(
        total_count=len(rows),
        flown_count=flown,
        cancelled_count=cancelled,
        monitoring_count=monitoring,
        recent=recent,
        ratings=ratings,
    )


# ---------------------------------------------------------------------------
# Orchestrator
# ---------------------------------------------------------------------------


def get_admin_digest_data(
    db: Session,
    since: datetime,
    until: datetime,
    *,
    period_label: str = "",
    base_url: str = "",
) -> AdminDigestData:
    """Build complete admin digest payload.

    Users and flights/briefings always cover the last 24h and 7 days before
    ``until``, edge bans the last 24h; the other sections cover
    ``since``..``until``.
    """
    day, week = until - _DAY, until - _WEEK
    return AdminDigestData(
        period_label=period_label,
        users=_get_users_section(db, day, until),
        users_7d=_get_users_section(db, week, until),
        signups=_get_signups_section(db, day, until),
        flights_briefings=_get_flights_briefings_section(db, day, until),
        flights_briefings_7d=_get_flights_briefings_section(db, week, until),
        performance=_get_performance_section(db, since, until),
        donations=_get_donations_section(db, since, until),
        edge_bans=_get_edge_bans_section(day, until),
        debriefs=_get_debriefs_section(db, since, until),
    )
