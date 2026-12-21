"""Which EUMETNET Open Radar Data (ORD) store to read, and when to try the other.

ORD keeps its 24-hour cache in two places with the same keys: the primary on
EUMETSAT's cloud and a backup at ECMWF.  Either can stop on its own.  The
primary did on 11 Nov 2026 (then on CloudFerro) and again on 21 Dec 2026, when
it kept answering but no new composite appeared after 05:30Z.  Between outages
it also runs late: on 20 Dec 2026, 10% of its DBZH frames were more than 13 min
old when they appeared, against 4.5 min at worst on the backup.

So callers ask for :func:`bases` and try each in turn, per object:

* **404 falls through but is not held against the store.**  It is how a stopped
  store looks, and also how the newest frame looks before it is published; the
  extra request is cheap either way.
* **An error or a timeout puts the store aside** for :data:`COOLDOWN`
  (:func:`mark_failed`), so a hanging host costs one timeout, not one per frame.

Because the backup often wins the race on a healthy day, "served by the backup"
says nothing about the primary.  :func:`note_backup_used` therefore asks the
primary for a frame it must have by now before it warns.
"""

from __future__ import annotations

import logging
import os
import time
from datetime import datetime, timedelta

from .opera import OPERA_S3_BUCKET, opera_key

logger = logging.getLogger(__name__)

# Hosted by EUMETSAT's European Weather Cloud, NOT AWS.  The bucket name alone
# does not locate it: `https://openradar-24h.s3.amazonaws.com` answers
# `NoSuchBucket`, and a 404 reads as "not published yet", so a wrong host
# collects nothing without an error.  Keep the hosts explicit.
#
# Primary since 8 Dec 2026 (ORD documentation, "Access"); the one before,
# ``https://s3.waw3-1.cloudferro.com/openradar-24h``, is empty.
OPERA_BASE_URL = f"https://s3.r1.cloud.eumetsat.int/{OPERA_S3_BUCKET}"
OPERA_BACKUP_BASE_URL = "https://object-store.os-api.cci1.ecmwf.int/openradar-24h-backup"

# Pins one base (endpoint + bucket) and turns the fallback off: for a store that
# serves bad data, or an address neither constant knows yet.
OPERA_BASE_URL_ENV = "WB_OPERA_BASE_URL"

#: How long a store that errored or timed out is left alone.
COOLDOWN = timedelta(minutes=10)
#: The primary is checked at most this often while the backup is serving.
CHECK_EVERY = timedelta(minutes=30)
#: Age of the frame the check asks for: late is normal, this late is not.
CHECK_FRAME_AGE = timedelta(minutes=30)

_CHECK_TIMEOUT = 15

# Process-wide: the collectors build a new session per call, and what one of
# them learns about a store is worth knowing in the others.
_failed_until: dict[str, float] = {}
_next_check: float | None = None
_primary_down = False


def _clock() -> float:
    return time.monotonic()


def reset() -> None:
    """Forget everything learned about the stores (tests)."""
    global _next_check, _primary_down
    _failed_until.clear()
    _next_check = None
    _primary_down = False


def configured_bases() -> tuple[str, ...]:
    """Every base this deployment may read, preferred first, no trailing slash."""
    override = os.environ.get(OPERA_BASE_URL_ENV, "").strip().rstrip("/")
    return (override,) if override else (OPERA_BASE_URL, OPERA_BACKUP_BASE_URL)


def available(bases: tuple[str, ...]) -> tuple[str, ...]:
    """``bases`` without those set aside; all of them when none is left."""
    now = _clock()
    return tuple(b for b in bases if _failed_until.get(b, 0.0) <= now) or bases


def bases() -> tuple[str, ...]:
    """The bases to try now, in order."""
    return available(configured_bases())


def mark_failed(base: str, reason: object) -> None:
    """Set ``base`` aside for :data:`COOLDOWN` after an error or a timeout."""
    _failed_until[base] = _clock() + COOLDOWN.total_seconds()
    logger.warning("ORD store %s failed, set aside for %s: %s", base, COOLDOWN, reason)


def note_backup_used(session, now: datetime) -> None:
    """The backup served a frame the primary did not: is the primary down?

    Asks at most every :data:`CHECK_EVERY`.  Warns each time it is still
    missing an old frame, and says so once when it is back.  Never raises.
    """
    global _next_check, _primary_down
    if _next_check is not None and _clock() < _next_check:
        return
    _next_check = _clock() + CHECK_EVERY.total_seconds()
    slot = (now - CHECK_FRAME_AGE).replace(second=0, microsecond=0)
    slot -= timedelta(minutes=slot.minute % 5)
    try:
        status = session.head(
            f"{OPERA_BASE_URL}/{opera_key(slot, 'DBZH')}", timeout=_CHECK_TIMEOUT
        ).status_code
        problem = None if status == 200 else f"HTTP {status}"
    except Exception as exc:
        problem = str(exc)
    if problem is not None:
        _primary_down = True
        logger.warning(
            "ORD primary %s does not have the %s frame (%s): radar is running on the backup %s",
            OPERA_BASE_URL, f"{slot:%Y-%m-%d %H:%MZ}", problem, OPERA_BACKUP_BASE_URL,
        )
    elif _primary_down:
        _primary_down = False
        logger.info("ORD primary %s is publishing again", OPERA_BASE_URL)
