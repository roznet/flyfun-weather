"""Admin API: user management, one-click approval, and API agent management."""

from __future__ import annotations

import hashlib
import hmac
import html as html_mod
import json
import logging
import os
import secrets
import time
import uuid
from base64 import urlsafe_b64encode
from datetime import date, datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field
from sqlalchemy import Integer, and_, case, distinct, func, literal, null, or_, select, union_all
from sqlalchemy.orm import Session

from flyfun_common.auth import derive_secret, is_dev_mode
from flyfun_common.db import get_db, DEV_USER_ID
from flyfun_common.db.deps import require_first_party_session
from flyfun_common.db.models import ApiTokenRow, UserPreferencesRow, UserRow
from flyfun_common.admin import (
    generate_api_token,
    hash_token,
    TOKEN_PREFIX,
)
from flyfun_common.db.models import CostLedgerRow
from flyfun_common.tokens import revoke_api_token, revoke_user_credentials
from weatherbrief.privacy import mask_email
from weatherbrief.db.models import (
    BriefingUsageRow, FlightRow, McpToolCallRow, UserPlatformDayRow,
)
from weatherbrief.notify.admin_email import (
    APPROVE_LINK_EXPIRY_SECONDS,
    APPROVE_LINK_KEY_PURPOSE,
    get_admin_emails,
    is_admin_email,
)
from weatherbrief.api.security import audit_admin_action

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/admin", tags=["admin"])

# --- Admin dependency ---

def admin_user_id(request: Request, db: Session) -> str:
    """Return the user_id if the request comes from a signed-in admin; raise otherwise.

    The plain function behind ``require_admin``: call this one directly (with
    the request's ``db``), never ``require_admin``, so no ``Depends`` default
    stands in for a real argument.

    Admin needs a signed-in session: the web cookie or the apps' session JWT.
    Any ``ff_`` API token, including a connector's, is refused with 403
    (``require_first_party_session``, which also applies the suspension and
    session-epoch checks). The email must then be in ADMIN_EMAILS. In dev mode
    the dev user is always admin. Raises 401/403.
    """
    user_id = require_first_party_session(request, db)

    if is_dev_mode():
        return user_id

    user = db.query(UserRow).filter(UserRow.id == user_id).first()
    if not user:
        raise HTTPException(status_code=401, detail="User not found")

    if not is_admin_email(user.email):
        raise HTTPException(status_code=403, detail="Admin access required")

    return user_id


def is_admin_request(request: Request, db: Session) -> bool:
    """True if ``admin_user_id`` accepts the request (admin privileges, not a 4xx)."""
    try:
        admin_user_id(request, db)
        return True
    except HTTPException:
        return False


def require_admin(
    request: Request,
    db: Session = Depends(get_db, scope="function"),
) -> str:
    """FastAPI dependency for admin routes (thin wrapper over ``admin_user_id``)."""
    return admin_user_id(request, db)


# --- Endpoints ---


@router.get("/freshness/markers")
def freshness_markers(
    _admin_id: str = Depends(require_admin),
):
    """Dump the freshness marker store for debugging + calibration (issue #108).

    For each (source, model) returns:
    - ``init`` / ``next_expected`` / ``last_check`` / ``slip_count`` — live state.
    - ``observations`` — recent ``(cycle_init, observed_at, delay_s)`` advances.
    - ``calibration`` — per-cycle-hour aggregate ``count`` / ``median_delay_s``
      / ``p90_delay_s`` plus the registry's currently-configured offset, so
      drift between observed and configured is visible at a glance.

    Empty marker list if the freshness loop hasn't bootstrapped yet (e.g.
    immediately after restart).
    """
    import math
    import statistics

    from weatherbrief.fetch.freshness import LOOP_INTERVAL
    from weatherbrief.fetch.freshness.markers import get_store
    from weatherbrief.fetch.freshness.registry import SOURCE_REGISTRY

    store = get_store()
    out = []
    for (source, model), m in store.all_sync().items():
        observations = []
        delays_by_hour: dict[int, list[int]] = {}
        for cycle_init, observed_at in m.observations:
            delay_s = int((observed_at - cycle_init).total_seconds())
            observations.append({
                "init": cycle_init.isoformat(),
                "observed_at": observed_at.isoformat(),
                "delay_s": delay_s,
            })
            delays_by_hour.setdefault(cycle_init.hour, []).append(delay_s)

        cfg = SOURCE_REGISTRY.get(source)
        calibration = []
        if cfg is not None:
            for hour in sorted(delays_by_hour):
                ds = sorted(delays_by_hour[hour])
                count = len(ds)
                # ``statistics.median`` averages the two middle values for
                # even counts; ``ds[count // 2]`` would return the upper
                # middle (biased high for small samples).
                median = int(statistics.median(ds))
                # Nearest-rank p90: ceil(count * 0.9) - 1.  ``int()`` would
                # truncate and underestimate (e.g. count=2 → idx 0 = min, not p90).
                p90_idx = max(0, math.ceil(count * 0.9) - 1)
                p90 = ds[p90_idx]
                configured = int(cfg.offset_for(hour).total_seconds())
                calibration.append({
                    "cycle_hour": hour,
                    "count": count,
                    "median_delay_s": median,
                    "p90_delay_s": p90,
                    "configured_offset_s": configured,
                    "drift_p90_vs_config_s": p90 - configured,
                })

        out.append({
            "source": source,
            "model": model,
            "init": m.init.isoformat(),
            "next_expected": m.next_expected.isoformat(),
            "last_check": m.last_check.isoformat() if m.last_check else None,
            "slip_count": m.slip_count,
            "published_at": m.published_at.isoformat() if m.published_at else None,
            "is_stale": m.is_stale(LOOP_INTERVAL),
            "observations": observations,
            "calibration": calibration,
        })
    out.sort(key=lambda r: r["source"])
    return {"loop_interval_seconds": int(LOOP_INTERVAL.total_seconds()), "markers": out}


@router.get("/users")
def list_users(
    period: str = Query(default="30d", pattern="^(30d|all)$"),
    limit: int = Query(default=25, ge=0),
    offset: int = Query(default=0, ge=0),
    _admin_id: str = Depends(require_admin),
    db: Session = Depends(get_db, scope="function"),
):
    """List all users with briefing and LLM-token counts.

    ``period`` controls the usage window: ``30d`` (last 30 days, default)
    or ``all`` (all time).  ``limit`` caps the number of human users
    returned (0 = unlimited).  Agents are always included.

    Database only — no per-user disk walk, which made this endpoint slow
    once there were hundreds of user pack directories.
    """
    now = datetime.now(timezone.utc)
    usage_since = (now - timedelta(days=30)) if period == "30d" else None

    users = db.query(UserRow).all()

    # Batch-query last activity (most recent briefing_usage) per user
    last_active_rows = (
        db.query(
            BriefingUsageRow.user_id,
            func.max(BriefingUsageRow.timestamp).label("last_active"),
        )
        .group_by(BriefingUsageRow.user_id)
        .all()
    )
    last_active_map = {r.user_id: r.last_active for r in last_active_rows}

    # Sort by last activity (falling back to last_login_at, then created_at)
    def _sort_key(u: UserRow) -> datetime:
        return last_active_map.get(u.id) or u.last_login_at or u.created_at or datetime.min.replace(tzinfo=timezone.utc)

    users.sort(key=_sort_key, reverse=True)

    # Batch-query usage grouped by user_id (filtered by period)
    usage_query = db.query(
        BriefingUsageRow.user_id,
        func.count().label("briefings"),
        func.coalesce(
            func.sum(BriefingUsageRow.llm_input_tokens), 0
        ).label("input_tokens"),
        func.coalesce(
            func.sum(BriefingUsageRow.llm_output_tokens), 0
        ).label("output_tokens"),
    )
    if usage_since is not None:
        usage_query = usage_query.filter(BriefingUsageRow.timestamp >= usage_since)
    usage_rows = usage_query.group_by(BriefingUsageRow.user_id).all()

    usage_map = {
        r.user_id: {
            "briefings": r.briefings,
            "total_tokens": int(r.input_tokens) + int(r.output_tokens),
        }
        for r in usage_rows
    }

    default_usage = {"briefings": 0, "total_tokens": 0}

    # Batch-query active token count and last-used per agent user
    token_stats_rows = (
        db.query(
            ApiTokenRow.user_id,
            func.count().label("token_count"),
            func.sum(func.cast(ApiTokenRow.revoked == False, Integer)).label("active_tokens"),  # noqa: E712
            func.max(ApiTokenRow.last_used_at).label("token_last_used"),
        )
        .group_by(ApiTokenRow.user_id)
        .all()
    )
    token_stats_map = {
        r.user_id: {
            "token_count": int(r.token_count),
            "active_tokens": int(r.active_tokens or 0),
            "token_last_used": r.token_last_used,
        }
        for r in token_stats_rows
    }

    user_list = []
    for u in users:
        is_agent = u.provider == "api_token"
        entry: dict = {
            "id": u.id,
            "email": u.email,
            "display_name": u.display_name,
            "provider": u.provider,
            "type": "agent" if is_agent else "human",
            "approved": u.approved,
            "created_at": u.created_at.isoformat() if u.created_at else None,
            "last_login_at": u.last_login_at.isoformat() if u.last_login_at else None,
            "last_active_at": last_active_map[u.id].isoformat() if u.id in last_active_map else None,
            "usage": usage_map.get(u.id, default_usage),
        }
        if is_agent:
            ts = token_stats_map.get(u.id, {"token_count": 0, "active_tokens": 0, "token_last_used": None})
            entry["token_count"] = ts["token_count"]
            entry["active_tokens"] = ts["active_tokens"]
            entry["token_last_used"] = ts["token_last_used"].isoformat() if ts["token_last_used"] else None
        user_list.append(entry)

    # Split humans / agents; paginate humans only
    humans = [u for u in user_list if u["type"] != "agent"]
    agents = [u for u in user_list if u["type"] == "agent"]
    total_humans = len(humans)
    if limit > 0:
        humans = humans[offset:offset + limit]
    elif offset > 0:
        humans = humans[offset:]

    return {
        "period": period,
        "total_humans": total_humans,
        "users": humans + agents,
    }


#: ``briefing_usage.triggered_by`` values nobody asked for at that moment.
#: NULL predates the column and was always a user request, so it counts as one.
_UNATTENDED_TRIGGERS = ("scheduler", "resume", "admin-script")


def _activity_windows(now: datetime) -> dict[str, tuple[datetime | None, datetime | None]]:
    """``[start, end)`` per activity column; ``None`` = unbounded. UTC days."""
    today = now.replace(hour=0, minute=0, second=0, microsecond=0)
    return {
        "today": (today, None),
        "yesterday": (today - timedelta(days=1), today),
        "week": (now - timedelta(days=7), None),
        "month": (now - timedelta(days=30), None),
        "lifetime": (None, None),
    }


def _day_windows(today: date) -> dict[str, tuple[date | None, date | None]]:
    """``_activity_windows`` on a calendar-day column: the 7/30-day windows
    include today, so "week" is today and the 6 days before."""
    return {
        "today": (today, None),
        "yesterday": (today - timedelta(days=1), today),
        "week": (today - timedelta(days=6), None),
        "month": (today - timedelta(days=29), None),
        "lifetime": (None, None),
    }


#: ``user_platform_days.platform`` values, in display order.
_PLATFORMS = ("ios", "android", "web", "mcp")


def _platform_mix(db: Session, since: date) -> list[dict]:
    """Users per combination of platforms used since ``since`` (e.g. ios+web: 4)."""
    upd = UserPlatformDayRow
    by_user: dict[str, set[str]] = {}
    for user_id, platform in db.execute(
        select(upd.user_id, upd.platform).where(upd.day >= since).distinct()
    ):
        by_user.setdefault(user_id, set()).add(platform)
    combos: dict[tuple[str, ...], int] = {}
    for platforms in by_user.values():
        key = tuple(p for p in _PLATFORMS if p in platforms) + tuple(sorted(platforms - set(_PLATFORMS)))
        combos[key] = combos.get(key, 0) + 1
    return [
        {"platforms": list(k), "users": n}
        for k, n in sorted(combos.items(), key=lambda kv: (-kv[1], kv[0]))
    ]


def _window_counts(db: Session, ts, user, windows, *, where=(), row=None, agg=func.count) -> dict:
    """Distinct ``user`` (and, with ``row``, ``agg(row)``) per window — one query.

    ``agg`` is ``func.count`` (non-NULL rows) or ``func.sum`` (a quantity).
    Every window is a conditional aggregate over the same scan, so a metric
    costs one pass over its (small) table however many columns the page shows.
    """
    cols = []
    for start, end in windows.values():
        bounds = [c for c in (
            ts >= start if start is not None else None,
            ts < end if end is not None else None,
        ) if c is not None]
        if bounds:
            cond = and_(*bounds)
            cols.append(func.count(distinct(case((cond, user)))))
            if row is not None:
                cols.append(agg(case((cond, row))))
        else:
            cols.append(func.count(distinct(user)))
            if row is not None:
                cols.append(agg(row))
    values = iter(db.execute(select(*cols).where(*where)).one())
    out: dict = {"users": {}, "count": {} if row is not None else None}
    for key in windows:
        out["users"][key] = int(next(values))
        if row is not None:
            out["count"][key] = int(next(values) or 0)
    return out


@router.get("/activity")
def activity_summary(
    _admin_id: str = Depends(require_admin),
    db: Session = Depends(get_db, scope="function"),
):
    """Who used the app, per window (today / yesterday / 7d / 30d / lifetime).

    One small query per metric. ``users`` is distinct accounts; ``count``
    (where present) is events, or a quantity for ``llm_tokens``.

    - ``new_users``: human accounts created.
    - ``active_users``: accounts that were seen in a web/app session
      (``users.last_seen_at``), created a flight, requested a briefing (web,
      app, Siri, MCP, trip) or called an MCP tool. ``last_seen_at`` is a
      last-seen value: exact for windows ending now, but "yesterday" misses
      readers also seen today. MCP connector sessions (token pings on every
      protocol request) don't count.
    - ``new_briefings``: flights created (each gets its first briefing).
    - ``refreshes``: user-requested briefings that weren't a flight's first.
    - ``mcp``: ``users`` = accounts that called an MCP tool or requested an
      MCP briefing (the latter covers history before the tool-call log);
      ``count`` = tool calls (logged since #873, purged after
      ``MCP_TOOL_CALL_RETENTION_DAYS``, 365 by default).
    - ``auto_refreshes``: scheduler-run briefings.
    - ``llm_tokens``: briefing-digest tokens (input + output), any trigger.
    - ``platform_<p>`` (ios / android / web / mcp): users who used that
      platform · user-days, on UTC calendar days (``user_platform_days``,
      recorded since #879). ``platform_mix_30d``: users per combination of
      platforms used in the last 30 days.
    """
    now = datetime.now(timezone.utc)
    windows = _activity_windows(now)
    day_windows = _day_windows(now.date())
    upd = UserPlatformDayRow
    bu = BriefingUsageRow
    user_requested = or_(bu.triggered_by.is_(None), bu.triggered_by.notin_(_UNATTENDED_TRIGGERS))
    first_briefing_ids = select(func.min(bu.id)).group_by(bu.flight_id)
    mcp = McpToolCallRow
    llm_tokens = func.coalesce(bu.llm_input_tokens, 0) + func.coalesce(bu.llm_output_tokens, 0)

    mcp_events = union_all(
        select(mcp.user_id.label("user_id"), mcp.ts.label("ts"), literal(1).label("n")),
        select(bu.user_id, bu.timestamp, null()).where(bu.triggered_by == "mcp"),
    ).subquery()
    any_activity = union_all(
        select(bu.user_id.label("user_id"), bu.timestamp.label("ts")).where(user_requested),
        select(FlightRow.user_id, FlightRow.created_at),
        select(mcp.user_id, mcp.ts),
        select(UserRow.id, UserRow.last_seen_at).where(UserRow.last_seen_at.isnot(None)),
    ).subquery()

    return {
        "windows": list(windows),
        "metrics": {
            "new_users": _window_counts(
                db, UserRow.created_at, UserRow.id, windows,
                where=(UserRow.provider != "api_token",),
            ),
            "active_users": _window_counts(
                db, any_activity.c.ts, any_activity.c.user_id, windows,
            ),
            "new_briefings": _window_counts(
                db, FlightRow.created_at, FlightRow.user_id, windows, row=FlightRow.id,
            ),
            "refreshes": _window_counts(
                db, bu.timestamp, bu.user_id, windows, row=bu.id,
                where=(user_requested, bu.id.notin_(first_briefing_ids)),
            ),
            "mcp": _window_counts(
                db, mcp_events.c.ts, mcp_events.c.user_id, windows, row=mcp_events.c.n,
            ),
            "auto_refreshes": _window_counts(
                db, bu.timestamp, bu.user_id, windows, row=bu.id,
                where=(bu.triggered_by == "scheduler",),
            ),
            "llm_tokens": _window_counts(
                db, bu.timestamp, bu.user_id, windows, row=llm_tokens, agg=func.sum,
                where=(bu.llm_digest.is_(True),),
            ),
            **{
                f"platform_{p}": _window_counts(
                    db, upd.day, upd.user_id, day_windows, row=upd.id,
                    where=(upd.platform == p,),
                )
                for p in _PLATFORMS
            },
        },
        "platform_mix_30d": _platform_mix(db, day_windows["month"][0]),
    }


@router.get("/users/{user_id}/costs")
def get_user_costs(
    user_id: str,
    limit: int = Query(default=50, ge=1, le=500),
    _admin_id: str = Depends(require_admin),
    db: Session = Depends(get_db, scope="function"),
):
    """Return detailed cost data for a single user (admin only)."""
    user = db.query(UserRow).filter(UserRow.id == user_id).first()
    if not user:
        raise HTTPException(status_code=404, detail="User not found")

    now = datetime.now(timezone.utc)
    month_start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)

    from weatherbrief.api.credits import SERVICE, _cost_since, other_llm_spend

    week_start = (now - timedelta(days=now.weekday())).replace(
        hour=0, minute=0, second=0, microsecond=0
    )

    cost_this_month = round(_cost_since(db, user_id, month_start), 4)
    cost_this_week = round(_cost_since(db, user_id, week_start), 4)

    # --- Total cost (all time) + total briefings ---
    total_cost_usd = round(float(
        db.query(func.coalesce(func.sum(CostLedgerRow.cost), 0.0))
        .filter(
            CostLedgerRow.user_id == user_id,
            CostLedgerRow.service == SERVICE,
            CostLedgerRow.category == "briefing",
        )
        .scalar()
    ), 4)

    total_briefings = (
        db.query(func.count())
        .select_from(CostLedgerRow)
        .filter(
            CostLedgerRow.user_id == user_id,
            CostLedgerRow.service == SERVICE,
            CostLedgerRow.category == "briefing",
        )
        .scalar()
    ) or 0

    avg_cost_usd = round(total_cost_usd / total_briefings, 4) if total_briefings > 0 else 0.0
    other_total = other_llm_spend(db, None, user_id)

    # --- Last active ---
    last_active_row = (
        db.query(func.max(BriefingUsageRow.timestamp))
        .filter(BriefingUsageRow.user_id == user_id)
        .scalar()
    )

    # --- Transactions with flight_id via briefing_usage join ---
    # Only a briefing row's reference_id is a briefing_usage id. A live
    # highlight's is the flight id itself, and casting that to an integer
    # would, on MySQL, keep any leading digits and join a stranger's row.
    tx_query = (
        db.query(CostLedgerRow, BriefingUsageRow.flight_id)
        .outerjoin(
            BriefingUsageRow,
            (CostLedgerRow.category == "briefing")
            & (func.cast(CostLedgerRow.reference_id, Integer) == BriefingUsageRow.id),
        )
        .filter(
            CostLedgerRow.user_id == user_id,
            CostLedgerRow.service == SERVICE,
        )
        .order_by(CostLedgerRow.created_at.desc())
        .limit(limit)
        .all()
    )
    transactions = []
    for ledger_row, flight_id in tx_query:
        breakdown = None
        if ledger_row.detail_json:
            try:
                breakdown = json.loads(ledger_row.detail_json)
            except (json.JSONDecodeError, TypeError):
                pass
        transactions.append({
            "id": ledger_row.id,
            "timestamp": ledger_row.created_at.isoformat() if ledger_row.created_at else "",
            "cost_usd": round(ledger_row.cost, 4),
            "category": ledger_row.category or ledger_row.action,
            "description": ledger_row.description or "",
            "breakdown": breakdown,
            "flight_id": flight_id or (
                ledger_row.reference_id
                if ledger_row.category == "live_highlight" else None
            ),
        })

    # --- Recent flights ---
    flights = (
        db.query(FlightRow)
        .filter(FlightRow.user_id == user_id)
        .order_by(FlightRow.created_at.desc())
        .limit(5)
        .all()
    )
    recent_flights = [
        {
            "flight_id": f.id,
            "route_name": f.route_name,
            "departure_time": f.departure_time.isoformat() if f.departure_time else None,
            "target_date": f.departure_time.strftime("%Y-%m-%d") if f.departure_time else "",
            "target_time_utc": f.departure_time.hour if f.departure_time else 0,
            "cruise_altitude_ft": f.cruise_altitude_ft,
            "created_at": f.created_at.isoformat() if f.created_at else None,
        }
        for f in flights
    ]

    # --- Aggregate cost breakdown from all briefing ledger entries ---
    briefing_entries = (
        db.query(CostLedgerRow.detail_json)
        .filter(
            CostLedgerRow.user_id == user_id,
            CostLedgerRow.service == SERVICE,
            CostLedgerRow.category == "briefing",
            CostLedgerRow.detail_json.isnot(None),
        )
        .all()
    )
    agg_breakdown = {
        "token_cost_usd": 0.0,
        "infra_share_usd": 0.0,
        "subscription_share_usd": 0.0,
        "storage_cost_usd": 0.0,
        "margin_usd": 0.0,
        "total_usd": 0.0,
    }
    # Prompt-cache saving is summed separately and stays absent unless at least
    # one row carries it: briefings charged before the field existed would
    # otherwise aggregate into a measured-looking $0.00.  It is informational —
    # already inside token_cost_usd — so it never joins the sums above.
    cache_saving_usd: float | None = None
    for (bj,) in briefing_entries:
        if not bj:
            continue
        try:
            bd = json.loads(bj)
        except (json.JSONDecodeError, TypeError):
            continue
        agg_breakdown["token_cost_usd"] += bd.get("token_cost_usd", 0.0)
        agg_breakdown["infra_share_usd"] += bd.get("infra_share_usd", 0.0)
        agg_breakdown["subscription_share_usd"] += bd.get("subscription_share_usd", 0.0)
        agg_breakdown["storage_cost_usd"] += bd.get("storage_cost_usd", 0.0)
        agg_breakdown["margin_usd"] += bd.get("margin_usd", 0.0)
        agg_breakdown["total_usd"] += bd.get("total_usd", 0.0)
        saving = bd.get("cache_saving_usd")
        if saving is not None:
            cache_saving_usd = (cache_saving_usd or 0.0) + saving
    # Round all aggregated values
    for k in agg_breakdown:
        agg_breakdown[k] = round(agg_breakdown[k], 4)
    if cache_saving_usd is not None:
        agg_breakdown["cache_saving_usd"] = round(cache_saving_usd, 4)

    return {
        "user": {
            "id": user.id,
            "email": user.email,
            "display_name": user.display_name,
            "approved": user.approved,
            "provider": user.provider,
            "created_at": user.created_at.isoformat() if user.created_at else None,
            "last_login_at": user.last_login_at.isoformat() if user.last_login_at else None,
            "last_active_at": last_active_row.isoformat() if last_active_row else None,
        },
        "summary": {
            "cost_this_week_usd": cost_this_week,
            "cost_this_month_usd": cost_this_month,
            "total_cost_usd": total_cost_usd,
            "total_briefings": total_briefings,
            "avg_cost_per_briefing_usd": avg_cost_usd,
        },
        "transactions": transactions,
        "recent_flights": recent_flights,
        "cost_breakdown": agg_breakdown,
        # Non-briefing LLM calls (live highlight, trip summary), kept out of
        # every figure above so the per-briefing numbers stay comparable (#741).
        "other_llm": {
            "total_usd": other_total["total_usd"],
            # From the all-time days rather than a second scan: days are UTC,
            # as `month_start` is.
            "this_month_usd": round(sum(
                d["cost_usd"] for d in other_total["by_day"]
                if d["date"] >= month_start.date().isoformat()
            ), 4),
            "calls": other_total["calls"],
            "by_category": other_total["by_category"],
        },
    }


@router.post("/users/{user_id}/approve")
def approve_user(
    request: Request,
    user_id: str,
    _admin_id: str = Depends(require_admin),
    db: Session = Depends(get_db, scope="function"),
):
    """Approve a pending user."""
    user = db.query(UserRow).filter(UserRow.id == user_id).first()
    if not user:
        raise HTTPException(status_code=404, detail="User not found")

    already = user.approved
    user.approved = True
    db.flush()
    logger.info("User %s (%s) approved by admin", mask_email(user.email), user.id)
    audit_admin_action(
        "approve_user", _admin_id, request,
        target_user_id=user.id, details=f"email={user.email}",
    )

    if not already:
        _send_welcome(user.email, user.display_name, request)

    return {"status": "approved", "user_id": user.id, "email": user.email}


class PirepPermissionsRequest(BaseModel):
    can_view: bool = True
    can_publish: bool = False


@router.post("/users/{user_id}/pirep-permissions")
def set_pirep_permissions(
    request: Request,
    user_id: str,
    body: PirepPermissionsRequest,
    _admin_id: str = Depends(require_admin),
    db: Session = Depends(get_db, scope="function"),
):
    """Set PIREP permissions for a user."""
    row = db.get(UserPreferencesRow, user_id)
    if not row:
        raise HTTPException(status_code=404, detail="User not found")

    data = json.loads(row.app_prefs_json) if row.app_prefs_json else {}
    data["pirep_can_view"] = body.can_view
    data["pirep_can_publish"] = body.can_publish
    row.app_prefs_json = json.dumps(data)
    db.flush()

    audit_admin_action(
        "set_pirep_permissions", _admin_id, request,
        target_user_id=user_id,
        details=f"can_view={body.can_view} can_publish={body.can_publish}",
    )
    return {"user_id": user_id, "pirep_can_view": body.can_view, "pirep_can_publish": body.can_publish}


@router.post("/pirep-permissions/bulk")
def bulk_set_pirep_permissions(
    request: Request,
    body: PirepPermissionsRequest,
    _admin_id: str = Depends(require_admin),
    db: Session = Depends(get_db, scope="function"),
):
    """Enable PIREP permissions for all approved users."""
    rows = db.query(UserPreferencesRow).join(
        UserRow, UserPreferencesRow.user_id == UserRow.id
    ).filter(UserRow.approved.is_(True)).all()

    count = 0
    for row in rows:
        data = json.loads(row.app_prefs_json) if row.app_prefs_json else {}
        data["pirep_can_view"] = body.can_view
        data["pirep_can_publish"] = body.can_publish
        row.app_prefs_json = json.dumps(data)
        count += 1
    db.flush()

    audit_admin_action(
        "bulk_pirep_permissions", _admin_id, request,
        details=f"can_view={body.can_view} can_publish={body.can_publish} count={count}",
    )
    return {"updated": count, "pirep_can_view": body.can_view, "pirep_can_publish": body.can_publish}


@router.get("/approve/{user_id}", response_class=HTMLResponse)
def one_click_approve(
    request: Request,
    user_id: str,
    ts: str,
    sig: str,
    db: Session = Depends(get_db, scope="function"),
):
    """One-click approval from email link. Auth is via HMAC signature, no login needed."""
    # Validate HMAC
    secret = derive_secret(APPROVE_LINK_KEY_PURPOSE)
    expected = hmac.new(
        secret.encode(), f"approve:{user_id}:{ts}".encode(), hashlib.sha256
    ).hexdigest()

    if not hmac.compare_digest(sig, expected):
        raise HTTPException(status_code=403, detail="Invalid approval link")

    # Check expiry
    try:
        link_time = int(ts)
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid timestamp")

    age = time.time() - link_time
    if age > APPROVE_LINK_EXPIRY_SECONDS:
        raise HTTPException(status_code=410, detail="Approval link expired")
    if age < 0:
        raise HTTPException(status_code=400, detail="Invalid timestamp")

    # Approve
    user = db.query(UserRow).filter(UserRow.id == user_id).first()
    if not user:
        raise HTTPException(status_code=404, detail="User not found")

    already = user.approved
    user.approved = True
    db.flush()

    if already:
        logger.info("One-click approve for %s — already approved", mask_email(user.email))
        status_msg = f"{user.display_name} ({user.email}) was already approved."
    else:
        logger.info("One-click approve for %s — approved", mask_email(user.email))
        status_msg = f"{user.display_name} ({user.email}) has been approved!"
        _send_welcome(user.email, user.display_name, request)
    audit_admin_action(
        "one_click_approve", "link", request,
        target_user_id=user.id, details=f"email={user.email} already={already}",
    )

    return _approve_html(status_msg)


def _send_welcome(email: str, name: str, request: Request) -> None:
    """Fire-and-forget welcome email to the newly approved user."""
    try:
        from weatherbrief.notify.admin_email import send_welcome_email

        base_url = str(request.base_url).rstrip("/")
        if not is_dev_mode():
            base_url = base_url.replace("http://", "https://")
        send_welcome_email(email, name, base_url)
    except Exception:
        logger.warning("Failed to send welcome email to %s", mask_email(email), exc_info=True)


def _approve_html(status_msg: str) -> str:
    """Render the one-click approval confirmation page."""
    safe_msg = html_mod.escape(status_msg)
    return f"""\
<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>User Approved — WeatherBrief</title>
  <style>
    body {{ font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', sans-serif;
           display: flex; justify-content: center; align-items: center; min-height: 80vh;
           background: #f8f9fa; color: #1a1a2e; }}
    .card {{ background: #fff; border: 1px solid #dee2e6; border-radius: 8px;
             padding: 2rem; text-align: center; max-width: 400px; box-shadow: 0 1px 3px rgba(0,0,0,0.08); }}
    .check {{ font-size: 2rem; margin-bottom: 0.5rem; }}
    .status-msg {{ color: #6c757d; margin: 0.75rem 0; }}
    a {{ color: #2563eb; text-decoration: none; }}
    a:hover {{ text-decoration: underline; }}
  </style>
</head>
<body>
  <div class="card">
    <div class="check">&#10003;</div>
    <h2>User Approved</h2>
    <p class="status-msg">{safe_msg}</p>
    <a href="/admin.html">Go to Admin Page</a>
  </div>
</body>
</html>"""


# --- API Agent management ---


def _generate_token() -> str:
    """Generate a random API token."""
    return generate_api_token()


def _hash_token(token: str) -> str:
    """SHA-256 hash a plaintext token for storage."""
    return hash_token(token)


class CreateAgentRequest(BaseModel):
    name: str = Field(max_length=256)


class CreateTokenRequest(BaseModel):
    name: str = Field("", max_length=256)


@router.post("/agents")
def create_agent(
    request: Request,
    body: CreateAgentRequest,
    _admin_id: str = Depends(require_admin),
    db: Session = Depends(get_db, scope="function"),
):
    """Create a bot/agent user with an initial API token.

    Returns the plaintext token exactly once — it cannot be retrieved later.
    """
    user_id = f"agent-{uuid.uuid4().hex[:12]}"
    user = UserRow(
        id=user_id,
        provider="api_token",
        provider_sub=uuid.uuid4().hex,
        email="",
        display_name=body.name,
        approved=True,
    )
    db.add(user)
    db.flush()
    db.add(UserPreferencesRow(user_id=user_id))

    plaintext = _generate_token()
    db.add(ApiTokenRow(
        user_id=user_id,
        token_hash=_hash_token(plaintext),
        name=body.name,
    ))
    db.flush()

    audit_admin_action(
        "create_agent", _admin_id, request,
        target_user_id=user_id, details=f"name={body.name}",
    )

    return {"user_id": user_id, "token": plaintext, "name": body.name}


@router.post("/agents/{user_id}/tokens")
def create_agent_token(
    request: Request,
    user_id: str,
    body: CreateTokenRequest,
    _admin_id: str = Depends(require_admin),
    db: Session = Depends(get_db, scope="function"),
):
    """Generate an additional API token for an existing agent user."""
    user = db.query(UserRow).filter(
        UserRow.id == user_id, UserRow.provider == "api_token"
    ).first()
    if not user:
        raise HTTPException(status_code=404, detail="Agent not found")

    plaintext = _generate_token()
    token_row = ApiTokenRow(
        user_id=user_id,
        token_hash=_hash_token(plaintext),
        name=body.name or user.display_name,
    )
    db.add(token_row)
    db.flush()
    audit_admin_action(
        "create_agent_token", _admin_id, request,
        target_user_id=user_id, details=f"token_id={token_row.id}",
    )

    return {"token": plaintext, "token_id": token_row.id}


@router.delete("/agents/{user_id}")
def revoke_agent(
    request: Request,
    user_id: str,
    _admin_id: str = Depends(require_admin),
    db: Session = Depends(get_db, scope="function"),
):
    """Revoke an agent user — disables account and all tokens."""
    user = db.query(UserRow).filter(
        UserRow.id == user_id, UserRow.provider == "api_token"
    ).first()
    if not user:
        raise HTTPException(status_code=404, detail="Agent not found")

    user.approved = False
    revoke_user_credentials(db, user_id)
    audit_admin_action(
        "revoke_agent", _admin_id, request,
        target_user_id=user_id, details=f"name={user.display_name}",
    )

    return {"status": "revoked", "user_id": user_id}


@router.get("/metrics")
def get_metrics(
    _admin_id: str = Depends(require_admin),
    db: Session = Depends(get_db, scope="function"),
):
    """Return refresh timing metrics and live queue state."""
    from weatherbrief.api.packs import refresh_registry

    # Live queue state
    snapshot = refresh_registry.queue_snapshot()
    current = {
        "active_refreshes": snapshot["refreshing"],
        "queued_refreshes": snapshot["queued"],
    }

    # Helper to build metrics for a time window
    def _window_metrics(since: datetime) -> dict:
        rows = (
            db.query(
                func.count().label("total"),
                func.avg(BriefingUsageRow.elapsed_seconds).label("avg_elapsed"),
                func.max(BriefingUsageRow.elapsed_seconds).label("max_elapsed"),
                func.avg(BriefingUsageRow.queue_wait_seconds).label("avg_queue_wait"),
                func.max(BriefingUsageRow.queue_wait_seconds).label("max_queue_wait"),
            )
            .filter(
                BriefingUsageRow.timestamp >= since,
                BriefingUsageRow.elapsed_seconds.isnot(None),
            )
            .one()
        )

        # p95 approximation: get the value at the 95th percentile position
        total = rows.total or 0
        p95_elapsed = None
        if total > 0:
            offset_95 = max(0, int(total * 0.95) - 1)
            p95_row = (
                db.query(BriefingUsageRow.elapsed_seconds)
                .filter(
                    BriefingUsageRow.timestamp >= since,
                    BriefingUsageRow.elapsed_seconds.isnot(None),
                )
                .order_by(BriefingUsageRow.elapsed_seconds.asc())
                .offset(offset_95)
                .limit(1)
                .first()
            )
            if p95_row:
                p95_elapsed = round(p95_row[0], 1)

        # by_trigger breakdown
        trigger_rows = (
            db.query(
                BriefingUsageRow.triggered_by,
                func.count().label("cnt"),
            )
            .filter(BriefingUsageRow.timestamp >= since)
            .group_by(BriefingUsageRow.triggered_by)
            .all()
        )
        by_trigger = {(r.triggered_by or "unknown"): r.cnt for r in trigger_rows}

        return {
            "total_refreshes": total,
            "avg_elapsed_seconds": round(float(rows.avg_elapsed), 1) if rows.avg_elapsed else None,
            "p95_elapsed_seconds": p95_elapsed,
            "avg_queue_wait_seconds": round(float(rows.avg_queue_wait), 1) if rows.avg_queue_wait else None,
            "max_queue_wait_seconds": round(float(rows.max_queue_wait), 1) if rows.max_queue_wait else None,
            "by_trigger": by_trigger,
        }

    now = datetime.now(timezone.utc)
    from datetime import timedelta

    return {
        "current": current,
        "last_24h": _window_metrics(now - timedelta(hours=24)),
        "last_7d": _window_metrics(now - timedelta(days=7)),
        "last_30d": _window_metrics(now - timedelta(days=30)),
    }


@router.get("/live-latency")
def get_live_latency(
    # Rows are aggregated in Python (~700 tick rows a day): 90 days keeps an
    # admin request bounded.
    days: int = Query(30, ge=1, le=90),
    _admin_id: str = Depends(require_admin),
    db: Session = Depends(get_db, scope="function"),
):
    """Observed latency (#751): daily p50/p95/max per hop, report time to device."""
    from weatherbrief.tasks.live_timing import latency_report

    return latency_report(db, days=days)


@router.delete("/agents/{user_id}/tokens/{token_id}")
def revoke_agent_token(
    request: Request,
    user_id: str,
    token_id: int,
    _admin_id: str = Depends(require_admin),
    db: Session = Depends(get_db, scope="function"),
):
    """Revoke a single API token."""
    token_row = db.query(ApiTokenRow).filter(
        ApiTokenRow.id == token_id,
        ApiTokenRow.user_id == user_id,
    ).first()
    if not token_row:
        raise HTTPException(status_code=404, detail="Token not found")

    revoke_api_token(db, token_row)
    audit_admin_action(
        "revoke_token", _admin_id, request,
        target_user_id=user_id, details=f"token_id={token_id}",
    )

    return {"status": "revoked", "token_id": token_id}


# ---------------------------------------------------------------------------
# Connected apps (dynamically-registered OAuth clients)
# ---------------------------------------------------------------------------


@router.get("/connected-apps")
def list_connected_apps(
    _admin_id: str = Depends(require_admin),
    db: Session = Depends(get_db, scope="function"),
):
    """List dynamically-registered OAuth apps (MCP connector, native/3rd-party
    apps) with usage stats aggregated from the tokens they were issued.

    One row per app **name** — multiple Dynamic Client Registrations that report
    the same ``client_name`` (e.g. Claude re-registering on each reconnect) are
    collapsed into a single row, so "Users" reflects distinct humans using the
    app rather than per-registration counts. The ``registrations`` field exposes
    how many underlying client_ids were merged. Apps whose registration has no
    ``client_name`` fall back to grouping by their opaque client_id.

    Only OAuth-issued tokens carry an ``oauth_client_id``; cookie sessions and
    manually-created agent tokens are excluded (they have no client).

    OAuth tokens are few, so we fetch the relevant rows and aggregate in Python
    — keeping the active-user and distinct-scope counts dialect-agnostic
    (SQLite dev / MySQL prod). Read-only — no mutations.
    """
    from flyfun_common.oauth.models import OAuthClientRow

    token_rows = (
        db.query(
            ApiTokenRow.oauth_client_id,
            ApiTokenRow.user_id,
            ApiTokenRow.scope,
            ApiTokenRow.revoked,
            ApiTokenRow.last_used_at,
            ApiTokenRow.created_at,
        )
        .filter(ApiTokenRow.oauth_client_id.isnot(None))
        .all()
    )

    # Resolve client metadata (display name + registration date) for every
    # referenced client_id, so we can group by the human-facing name.
    client_ids = {row[0] for row in token_rows}
    clients = {}
    if client_ids:
        clients = {
            c.id: c
            for c in db.query(OAuthClientRow)
            .filter(OAuthClientRow.id.in_(list(client_ids)))
            .all()
        }

    def _name_for(cid: str) -> str:
        c = clients.get(cid)
        return c.client_name if (c and c.client_name) else cid

    # Aggregate per app name, merging all of that app's registrations.
    agg: dict[str, dict] = {}
    for cid, user_id, scope, revoked, last_used, created in token_rows:
        name = _name_for(cid)
        a = agg.setdefault(
            name,
            {
                "client_ids": set(),
                "tokens_total": 0,
                "tokens_active": 0,
                "users": set(),
                "users_active": set(),
                "scopes": set(),
                "last_used": None,
                "registered": None,  # earliest registration across this app
            },
        )
        a["client_ids"].add(cid)
        a["tokens_total"] += 1
        a["users"].add(user_id)
        if not revoked:
            a["tokens_active"] += 1
            a["users_active"].add(user_id)
        if scope:
            a["scopes"].update(scope.split())
        if last_used and (a["last_used"] is None or last_used > a["last_used"]):
            a["last_used"] = last_used
        client = clients.get(cid)
        reg = client.created_at if (client and client.created_at) else created
        if reg and (a["registered"] is None or reg < a["registered"]):
            a["registered"] = reg

    apps = [
        {
            "name": name,
            "scopes": sorted(a["scopes"]),
            "users": len(a["users_active"]),
            "users_total": len(a["users"]),
            "tokens_active": a["tokens_active"],
            "tokens_total": a["tokens_total"],
            "registrations": len(a["client_ids"]),
            "last_used": a["last_used"].isoformat() if a["last_used"] else None,
            "registered": a["registered"].isoformat() if a["registered"] else None,
        }
        for name, a in agg.items()
    ]

    # Most-recently-used first; never-used (None) sink to the bottom.
    apps.sort(key=lambda x: x["last_used"] or "", reverse=True)
    return {"apps": apps}


# ---------------------------------------------------------------------------
# API usage (subscription limit monitoring)
# ---------------------------------------------------------------------------


@router.get("/api-usage")
def get_api_usage(
    _admin_id: str = Depends(require_admin),
    db: Session = Depends(get_db, scope="function"),
):
    """Return API call totals grouped by service and pipeline."""
    from weatherbrief.api.usage import get_api_usage_summary

    return get_api_usage_summary(db)


# ---------------------------------------------------------------------------
# Verification stats
# ---------------------------------------------------------------------------


@router.get("/verification")
def get_verification_stats(
    period: str = Query(default="24h", pattern=r"^(24h|7d|30d)$"),
    source: str = Query(default="flight", pattern=r"^(flight|standalone)$"),
    country: str | None = Query(default=None, min_length=2, max_length=2),
    icao: str | None = Query(default=None, min_length=4, max_length=4),
    _admin_id: str = Depends(require_admin),
    db: Session = Depends(get_db, scope="function"),
):
    """Return verification accuracy stats for the requested period."""
    from weatherbrief.tasks.cache_builder import get_cached, is_stale
    from weatherbrief.tasks.verification_stats import get_digest_data

    # Filtered views (country/airport) always run live — small result set
    has_filter = bool(icao or country)

    if not has_filter:
        cache_key = f"stats:{source}:{period}"
        if not is_stale(db, cache_key, source):
            cached = get_cached(db, cache_key)
            if cached is not None:
                return cached

    now = datetime.now(timezone.utc)
    hours = {"24h": 24, "7d": 168, "30d": 720}[period]
    since = now - timedelta(hours=hours)

    # Build ICAO filter from country prefix or specific airport
    icao_filter: list[str] | None = None
    if icao:
        icao_filter = [icao.upper()]
    elif country:
        icao_filter = _get_country_icaos(country.upper())

    data = get_digest_data(
        db, since, now,
        source=source,
        period_label=period,
        include_7d=(period != "7d"),
        icao_filter=icao_filter,
    )
    return data.model_dump(mode="json")


def _get_country_icaos(prefix: str) -> list[str] | None:
    """Load ICAO codes for a country prefix from the watchlist."""
    from weatherbrief.tasks.airport_watchlist import get_configs_dir, load_watchlist

    try:
        watchlist = load_watchlist(get_configs_dir())
        return watchlist.get(prefix)
    except FileNotFoundError:
        return None


@router.get("/verification/airports")
def get_verification_airports(
    _admin_id: str = Depends(require_admin),
):
    """Return the airport watchlist grouped by country prefix."""
    from weatherbrief.tasks.airport_watchlist import get_configs_dir, load_watchlist

    try:
        return load_watchlist(get_configs_dir())
    except FileNotFoundError:
        return {}


# ---------------------------------------------------------------------------
# Admin digest on demand
# ---------------------------------------------------------------------------


@router.post("/digest/send")
def send_digest_now(
    period: str = Query(default="24h", pattern=r"^(24h|7d)$"),
    _admin_id: str = Depends(require_admin),
    db: Session = Depends(get_db, scope="function"),
):
    """Send the admin digest email on demand for the given period."""
    from weatherbrief.notify.admin_digest_email import send_admin_digest
    from weatherbrief.tasks.admin_digest_stats import get_admin_digest_data

    admin_emails = get_admin_emails()
    if not admin_emails:
        raise HTTPException(status_code=400, detail="No ADMIN_EMAILS configured")

    now = datetime.now(timezone.utc)
    hours = {"24h": 24, "7d": 168}[period]
    since = now - timedelta(hours=hours)
    period_label = f"{period} — {now.strftime('%Y-%m-%d %H:%M')}Z"

    base_url = os.environ.get("WEATHERBRIEF_BASE_URL", "https://weather.flyfun.aero")
    data = get_admin_digest_data(db, since, now, period_label=period_label, base_url=base_url)
    send_admin_digest(admin_emails, data)

    return {"status": "sent", "recipients": admin_emails, "period": period}


@router.get("/digest/preview")
def preview_digest(
    period: str = Query(default="24h", pattern=r"^(24h|7d)$"),
    _admin_id: str = Depends(require_admin),
    db: Session = Depends(get_db, scope="function"),
):
    """Return the admin digest data as JSON (preview without sending)."""
    from weatherbrief.tasks.admin_digest_stats import get_admin_digest_data

    now = datetime.now(timezone.utc)
    hours = {"24h": 24, "7d": 168}[period]
    since = now - timedelta(hours=hours)
    period_label = f"{period} — {now.strftime('%Y-%m-%d %H:%M')}Z"

    base_url = os.environ.get("WEATHERBRIEF_BASE_URL", "https://weather.flyfun.aero")
    data = get_admin_digest_data(db, since, now, period_label=period_label, base_url=base_url)
    return data.model_dump(mode="json")


@router.post("/onboarding/reset", status_code=204)
def reset_my_onboarding(
    admin_id: str = Depends(require_admin),
    db: Session = Depends(get_db, scope="function"),
):
    """Reset the calling admin's onboarding flags so the welcome wizard replays.

    Server-side this clears ``setup_completed`` on the admin's preferences row.
    The tour-offered flag lives in browser localStorage and is cleared client-
    side; see the settings page Admin section.
    """
    row = db.get(UserPreferencesRow, admin_id)
    if row is None:
        row = UserPreferencesRow(user_id=admin_id)
        db.add(row)
    row.setup_completed = False
    db.flush()
