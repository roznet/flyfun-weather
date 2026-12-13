"""Per-user product limits and the service-wide daily LLM budget.

One home for every count- or quota-style limit a user can run into, so the
numbers, their env overrides and the admin exemption live in one place. See
``designs/multi-user-deployment.md`` → "Per-user limits" for the table.

Shape of a refusal: HTTP 429 with a plain-sentence ``detail`` — the same shape
the clients already render for the refresh and PIREP limits.

Every limit is read from the environment on each call (cheap, and lets tests
and an operator change it without a code change). ``0`` or a negative value
disables that limit. Admins (``ADMIN_EMAILS``) and dev mode are exempt from
the per-user limits; the LLM budget also exempts admins.

Counting choices:

* **Flights** — only flights with a future departure count, plus flights
  created per UTC day. Past flights are history and never count.
* **Refresh runs** — counted from ``briefing_refresh_jobs``, the row every
  refresh path writes when it is admitted to the registry, i.e. *before* the
  pipeline runs. A run the refresh gate declined (``skipped``) did no work and
  is not counted; any other outcome (running, succeeded, failed, abandoned)
  is, so a run that fails part-way is not free to repeat. Resumes after a
  restart are not checked again: they finish a run already counted.
"""

from __future__ import annotations

import logging
import os
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timezone

from fastapi import HTTPException
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------


def _env_int(name: str, default: int) -> int:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError:
        logger.warning("Ignoring non-integer %s=%r, using %d", name, raw, default)
        return default


def _env_float(name: str, default: float) -> float:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        return float(raw)
    except ValueError:
        logger.warning("Ignoring non-numeric %s=%r, using %s", name, raw, default)
        return default


@dataclass(frozen=True)
class Limits:
    future_flights: int
    flights_per_day: int
    auto_refresh_flights: int
    profiles: int
    trips: int
    push_devices: int
    refreshes_per_day: int
    refreshes_per_flight_per_day: int
    trip_summaries_per_day: int
    llm_daily_budget_usd: float


def limits() -> Limits:
    """The limits in force, from the environment with defaults."""
    return Limits(
        future_flights=_env_int("WB_LIMIT_FUTURE_FLIGHTS", 50),
        flights_per_day=_env_int("WB_LIMIT_FLIGHTS_PER_DAY", 40),
        auto_refresh_flights=_env_int("WB_LIMIT_AUTO_REFRESH_FLIGHTS", 15),
        profiles=_env_int("WB_LIMIT_PROFILES", 30),
        trips=_env_int("WB_LIMIT_TRIPS", 50),
        push_devices=_env_int("WB_LIMIT_PUSH_DEVICES", 10),
        refreshes_per_day=_env_int("WB_LIMIT_REFRESHES_PER_DAY", 100),
        refreshes_per_flight_per_day=_env_int("WB_LIMIT_REFRESHES_PER_FLIGHT_PER_DAY", 24),
        trip_summaries_per_day=_env_int("WB_LIMIT_TRIP_SUMMARIES_PER_DAY", 20),
        llm_daily_budget_usd=_env_float("WB_LLM_DAILY_BUDGET_USD", 25.0),
    )


def _enabled(cap: int | float) -> bool:
    return cap > 0


def utc_day_start(now: datetime | None = None) -> datetime:
    now = now or datetime.now(timezone.utc)
    return now.replace(hour=0, minute=0, second=0, microsecond=0)


# ---------------------------------------------------------------------------
# Exemption
# ---------------------------------------------------------------------------


def is_exempt(db: Session | None, user_id: str | None) -> bool:
    """Dev mode, or a user whose email is in ``ADMIN_EMAILS``."""
    from flyfun_common.auth import is_dev_mode

    if is_dev_mode():
        return True
    if not user_id:
        return False
    from weatherbrief.db.models import UserRow
    from weatherbrief.notify.admin_email import get_admin_emails, is_admin_email

    if not get_admin_emails():
        return False

    def _lookup(session: Session) -> bool:
        email = session.query(UserRow.email).filter(UserRow.id == user_id).scalar()
        return is_admin_email(email)

    if db is not None:
        return _lookup(db)
    from flyfun_common.db import SessionLocal

    if SessionLocal.kw.get("bind") is None:
        return False
    session = SessionLocal()
    try:
        return _lookup(session)
    finally:
        session.close()


def log_limit_hit(limit: str, user_id: str | None, detail: str = "", **context) -> None:
    """One grep-able ``LIMIT_HIT`` line for every limit that refuses a request.

    The access log only shows the 429, not which limit sent it; this line names
    the limit and the user so a refusal can be traced without re-deriving it.
    """
    extra = "".join(f" {k}={v}" for k, v in context.items() if v is not None)
    logger.info("LIMIT_HIT limit=%s user=%s%s detail=%r", limit, user_id, extra, detail)


def limit_reached(detail: str, *, limit: str, user_id: str | None, **context) -> HTTPException:
    """The one refusal shape: 429 with a sentence the clients show as-is."""
    log_limit_hit(limit, user_id, detail, **context)
    return HTTPException(status_code=429, detail=detail)


# ---------------------------------------------------------------------------
# Flights
# ---------------------------------------------------------------------------


def count_future_flights(db: Session, user_id: str, now: datetime | None = None) -> int:
    from weatherbrief.db.models import FlightRow

    now = now or datetime.now(timezone.utc)
    return int(
        db.query(func.count(FlightRow.id))
        .filter(FlightRow.user_id == user_id, FlightRow.departure_time >= now)
        .scalar() or 0
    )


def count_flights_created_today(db: Session, user_id: str, now: datetime | None = None) -> int:
    from weatherbrief.db.models import FlightRow

    return int(
        db.query(func.count(FlightRow.id))
        .filter(FlightRow.user_id == user_id, FlightRow.created_at >= utc_day_start(now))
        .scalar() or 0
    )


def check_flight_create(db: Session, user_id: str, departure_time: datetime) -> None:
    """Refuse a new flight past the upcoming-flights or per-day creation cap."""
    lim = limits()
    if not (_enabled(lim.future_flights) or _enabled(lim.flights_per_day)):
        return
    if is_exempt(db, user_id):
        return
    now = datetime.now(timezone.utc)
    if _enabled(lim.flights_per_day) and count_flights_created_today(db, user_id, now) >= lim.flights_per_day:
        raise limit_reached(
            f"You have created {lim.flights_per_day} flights today, the daily maximum. "
            "Try again tomorrow (UTC).",
            limit="flights_per_day", user_id=user_id,
        )
    if (
        _enabled(lim.future_flights)
        and departure_time >= now
        and count_future_flights(db, user_id, now) >= lim.future_flights
    ):
        raise limit_reached(
            f"You already have {lim.future_flights} upcoming flights, the maximum. "
            "Delete one you no longer need to add another.",
            limit="future_flights", user_id=user_id,
        )


def check_future_flight_slot(db: Session, user_id: str) -> None:
    """Refuse turning a past flight into an upcoming one past the cap (move)."""
    lim = limits()
    if not _enabled(lim.future_flights) or is_exempt(db, user_id):
        return
    if count_future_flights(db, user_id) >= lim.future_flights:
        raise limit_reached(
            f"You already have {lim.future_flights} upcoming flights, the maximum. "
            "Delete one you no longer need to add another.",
            limit="future_flights", user_id=user_id,
        )


# ---------------------------------------------------------------------------
# Auto-refresh
# ---------------------------------------------------------------------------


def auto_refresh_flight_ids(db: Session, user_id: str, now: datetime | None = None) -> set[str]:
    """Upcoming flights the scheduler refreshes: own flag or their trip's.

    The same admission rule as ``scheduler._find_due_flights``.
    """
    from weatherbrief.db.models import FlightRow, FlightTripRow

    now = now or datetime.now(timezone.utc)
    stmt = (
        select(FlightRow.id)
        .outerjoin(FlightTripRow, FlightRow.trip_id == FlightTripRow.id)
        .where(FlightRow.user_id == user_id)
        .where(FlightRow.departure_time >= now)
        .where(or_(FlightRow.auto_refresh.is_(True), FlightTripRow.auto_refresh.is_(True)))
    )
    return set(db.execute(stmt).scalars().all())


def check_auto_refresh(
    db: Session, user_id: str, flight_ids=(), *, new_flights: int = 0,
) -> None:
    """Refuse turning auto-refresh on past the cap.

    ``flight_ids`` are existing upcoming flights about to become
    auto-refreshed (those already counted are not counted twice);
    ``new_flights`` counts flights being created into an auto-refreshing trip.
    """
    lim = limits()
    if not _enabled(lim.auto_refresh_flights) or not (flight_ids or new_flights):
        return
    if is_exempt(db, user_id):
        return
    current = auto_refresh_flight_ids(db, user_id)
    added = len(set(flight_ids) - current) + new_flights
    if not added:
        return
    if len(current) + added > lim.auto_refresh_flights:
        raise limit_reached(
            f"Auto-refresh is limited to {lim.auto_refresh_flights} upcoming flights "
            f"(you have {len(current)}). Turn it off on another flight first.",
            limit="auto_refresh_flights", user_id=user_id,
        )


def upcoming_flight_ids(db: Session, flight_ids: list[str]) -> set[str]:
    """Of ``flight_ids``, those with a departure still ahead."""
    if not flight_ids:
        return set()
    from weatherbrief.db.models import FlightRow

    now = datetime.now(timezone.utc)
    return set(
        db.execute(
            select(FlightRow.id).where(
                FlightRow.id.in_(list(flight_ids)), FlightRow.departure_time >= now,
            )
        ).scalars().all()
    )


# ---------------------------------------------------------------------------
# Profiles, trips, devices
# ---------------------------------------------------------------------------


def check_profile_create(db: Session, user_id: str) -> None:
    from weatherbrief.db.models import FlightProfileRow

    lim = limits()
    if not _enabled(lim.profiles) or is_exempt(db, user_id):
        return
    n = int(
        db.query(func.count(FlightProfileRow.id))
        .filter(FlightProfileRow.user_id == user_id).scalar() or 0
    )
    if n >= lim.profiles:
        raise limit_reached(
            f"You have {n} profiles, the maximum is {lim.profiles}. "
            "Delete one you no longer use to add another.",
            limit="profiles", user_id=user_id,
        )


def check_trip_create(db: Session, user_id: str) -> None:
    from weatherbrief.db.models import FlightTripRow

    lim = limits()
    if not _enabled(lim.trips) or is_exempt(db, user_id):
        return
    n = int(
        db.query(func.count(FlightTripRow.id))
        .filter(FlightTripRow.user_id == user_id).scalar() or 0
    )
    if n >= lim.trips:
        raise limit_reached(
            f"You have {n} trips, the maximum is {lim.trips}. "
            "Delete one you no longer need to add another.",
            limit="trips", user_id=user_id,
        )


def trim_push_devices(db: Session, user_id: str, keep_token: str) -> int:
    """Keep at most the cap of push devices: drop the least recently registered.

    A device registering is the one the pilot is holding, so it always wins:
    the oldest registrations (by ``updated_at``, refreshed on every app launch)
    are the ones that go. Refusing instead would fail silently on the newest
    phone — the apps do not surface a failed registration. Returns how many
    rows were removed.
    """
    from weatherbrief.db.models import DeviceTokenRow

    lim = limits()
    if not _enabled(lim.push_devices) or is_exempt(db, user_id):
        return 0
    db.flush()
    rows = (
        db.query(DeviceTokenRow)
        .filter(DeviceTokenRow.user_id == user_id)
        .order_by(DeviceTokenRow.updated_at.desc(), DeviceTokenRow.id.desc())
        .all()
    )
    keep = [r for r in rows if r.token == keep_token]
    others = [r for r in rows if r.token != keep_token]
    surplus = others[max(0, lim.push_devices - len(keep)):]
    for row in surplus:
        db.delete(row)
    if surplus:
        logger.info("Removed %d oldest push device(s) for %s (cap %d)", len(surplus), user_id, lim.push_devices)
    return len(surplus)


# ---------------------------------------------------------------------------
# Refresh runs
# ---------------------------------------------------------------------------


def _counted_runs(db: Session, *filters) -> int:
    from weatherbrief.db.models import BriefingRefreshJobRow

    return int(
        db.query(func.count(BriefingRefreshJobRow.id))
        .filter(
            BriefingRefreshJobRow.created_at >= utc_day_start(),
            BriefingRefreshJobRow.status != "skipped",
            *filters,
        )
        .scalar() or 0
    )


def refresh_quota_message(db: Session, user_id: str, flight_id: str) -> str | None:
    """Why a new refresh run would be over quota, or ``None`` when it is not."""
    from weatherbrief.db.models import BriefingRefreshJobRow

    lim = limits()
    if not (_enabled(lim.refreshes_per_day) or _enabled(lim.refreshes_per_flight_per_day)):
        return None
    if is_exempt(db, user_id):
        return None
    if _enabled(lim.refreshes_per_flight_per_day):
        n = _counted_runs(db, BriefingRefreshJobRow.flight_id == flight_id)
        if n >= lim.refreshes_per_flight_per_day:
            return (
                f"This flight has been refreshed {n} times today, the daily maximum "
                "per flight. It can be refreshed again tomorrow (UTC)."
            )
    if _enabled(lim.refreshes_per_day):
        n = _counted_runs(db, BriefingRefreshJobRow.user_id == user_id)
        if n >= lim.refreshes_per_day:
            return (
                f"You have used today's {lim.refreshes_per_day} briefing refreshes. "
                "Refreshes are available again tomorrow (UTC)."
            )
    return None


def check_refresh_quota(db: Session, user_id: str, flight_id: str) -> None:
    """429 when a new refresh run for ``flight_id`` would be over quota."""
    message = refresh_quota_message(db, user_id, flight_id)
    if message is not None:
        raise limit_reached(message, limit="refresh_quota", user_id=user_id, flight=flight_id)


# ---------------------------------------------------------------------------
# Trip summaries
# ---------------------------------------------------------------------------


def trip_summary_quota_left(db: Session, user_id: str) -> bool:
    """True while the user has trip-summary generations left today."""
    from flyfun_common.db.models import CostLedgerRow

    from weatherbrief.api.credits import SERVICE

    lim = limits()
    if not _enabled(lim.trip_summaries_per_day) or is_exempt(db, user_id):
        return True
    n = int(
        db.query(func.count(CostLedgerRow.id))
        .filter(
            CostLedgerRow.user_id == user_id,
            CostLedgerRow.service == SERVICE,
            CostLedgerRow.category == "trip_summary",
            CostLedgerRow.created_at >= utc_day_start(),
        )
        .scalar() or 0
    )
    if n >= lim.trip_summaries_per_day:
        log_limit_hit("trip_summaries_per_day", user_id, f"{n} of {lim.trip_summaries_per_day}")
        return False
    return True


# ---------------------------------------------------------------------------
# Service-wide daily LLM budget
# ---------------------------------------------------------------------------

#: Ledger categories that are not LLM spend made on behalf of users.
_NOT_LLM_CATEGORIES = ("topup", "node")

#: How long a computed spend figure is reused. The check runs before every
#: LLM call; the ledger has no created_at index, so the figure is cached.
_SPEND_CACHE_SECONDS = 300.0

_spend_lock = threading.Lock()
_spend_cache: dict[str, float | str] = {}
_alerted_day: dict[str, str] = {}


def _reset_llm_budget_state() -> None:
    """Forget the cached spend and the alert marker (tests)."""
    with _spend_lock:
        _spend_cache.clear()
        _alerted_day.clear()


def compute_llm_spend_today(db: Session) -> float:
    """USD of LLM tokens in today's (UTC) ledger, across every user.

    Briefing rows carry the whole briefing charge in ``cost``; only their
    ``token_cost_usd`` is LLM spend. Every other category (trip summary, live
    highlight, translation, triage) is a per-call LLM charge in ``cost``.
    """
    from flyfun_common.db.models import CostLedgerRow

    from weatherbrief.api.credits import SERVICE
    from weatherbrief.costs import briefing_ledger_figures

    rows = (
        db.query(CostLedgerRow.category, CostLedgerRow.cost, CostLedgerRow.detail_json)
        .filter(
            CostLedgerRow.service == SERVICE,
            CostLedgerRow.created_at >= utc_day_start(),
            or_(CostLedgerRow.category.is_(None), CostLedgerRow.category.notin_(_NOT_LLM_CATEGORIES)),
        )
        .all()
    )
    total = 0.0
    for category, cost, detail_json in rows:
        if category == "briefing":
            total += briefing_ledger_figures(detail_json)[0]
        elif category is not None:
            total += float(cost or 0.0)
    return total


def llm_spend_today(db: Session | None = None) -> float:
    """Today's LLM spend, cached for a few minutes.

    The cache means the budget can be overshot by up to that much spend: a
    call admitted on a figure just under the budget is not re-checked.
    """
    day = utc_day_start().date().isoformat()
    now = time.monotonic()
    with _spend_lock:
        if _spend_cache.get("day") == day and now - float(_spend_cache.get("at", 0.0)) < _SPEND_CACHE_SECONDS:
            return float(_spend_cache["spent"])
    if db is not None:
        spent = compute_llm_spend_today(db)
    else:
        from flyfun_common.db import SessionLocal

        if SessionLocal.kw.get("bind") is None:
            # No database bound (a CLI or test that never opened one): there
            # is no ledger to read, so there is nothing to hold back.
            return 0.0
        session = SessionLocal()
        try:
            spent = compute_llm_spend_today(session)
        finally:
            session.close()
    with _spend_lock:
        _spend_cache.update(day=day, at=now, spent=spent)
    return spent


def llm_budget_exhausted(db: Session | None = None, *, user_id: str | None = None) -> bool:
    """True when today's service-wide LLM spend has reached the budget.

    Admins (when ``user_id`` is given) are never held back. Never raises: a
    failure to read the ledger lets the call through rather than blocking
    every summary on an accounting error.
    """
    budget = limits().llm_daily_budget_usd
    if not _enabled(budget):
        return False
    try:
        if user_id is not None and is_exempt(db, user_id):
            return False
        spent = llm_spend_today(db)
    except Exception:
        logger.warning("LLM budget check failed; allowing the call", exc_info=True)
        return False
    if spent < budget:
        return False
    _alert_once(spent, budget)
    return True


def _alert_once(spent: float, budget: float) -> None:
    """One admin email per UTC day the budget is reached (in this process)."""
    day = utc_day_start().date().isoformat()
    with _spend_lock:
        if _alerted_day.get("day") == day:
            return
        _alerted_day["day"] = day
    logger.warning("LLM_BUDGET_REACHED spent=%.2f budget=%.2f — skipping non-admin AI generation", spent, budget)

    def _send() -> None:
        try:
            from weatherbrief.notify.admin_email import send_llm_budget_alert

            send_llm_budget_alert(spent, budget)
        except Exception:
            logger.warning("LLM budget alert email failed", exc_info=True)

    threading.Thread(target=_send, name="llm-budget-alert", daemon=True).start()


LLM_BUDGET_MESSAGE = (
    "AI summaries are paused for the rest of the day (UTC): the service's daily "
    "AI budget has been reached. The briefing itself is unaffected."
)

