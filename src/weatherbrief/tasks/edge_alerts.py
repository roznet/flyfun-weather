"""Alerts about an attacker who got further than a scanner, found at the edge.

The checks and their thresholds live on the host, next to the logs they read
(digitalocean repo, ``shared-infra/caddy/edge_alerts.py``, run by autoban every
5 minutes). This module reads the resulting ``alerts.jsonl`` for the admin
digest, and mails each alert to the admins once, as soon as it appears.
"""

from __future__ import annotations

import json
import logging
import os
import time
from datetime import datetime, timezone
from pathlib import Path

from weatherbrief import paths
from weatherbrief.models.verification import EdgeAlertInfo, EdgeAlertsSectionData

logger = logging.getLogger(__name__)

# Caddy autoban state dir, mounted read-only into the container.
_AUTOBAN_DIR_DEFAULT = "/app/autoban"
_ALERT_LOG_NAME = "alerts.jsonl"

#: autoban rewrites the file every 5 min. Older than this, nobody is watching.
STALE_AFTER_S = 30 * 60

_MAILED_FILE = "edge_alerts_mailed.json"
_DAY_S = 24 * 3600
_MAILED_KEEP_S = 40 * _DAY_S  # longer than autoban keeps an alert (30 days)
_STOPPED_KEY = "watch-stopped"

# Mailed by this process: what stops a mail every 5 minutes when the state
# file can't be written (disk full).
_mailed_here: dict[str, float] = {}


def autoban_dir() -> Path:
    return Path(os.environ.get("AUTOBAN_DIR", _AUTOBAN_DIR_DEFAULT).strip())


def read_edge_alerts(since: datetime, until: datetime) -> EdgeAlertsSectionData:
    """Alerts whose IP was still active in the window, latest first.

    ``available`` is False when the file is missing, unreadable or stale: the
    checks are not running, which must never read as "no alerts".
    """
    log = autoban_dir() / _ALERT_LOG_NAME
    try:
        age = time.time() - log.stat().st_mtime
        lines = log.read_text().splitlines()
    except OSError:
        return EdgeAlertsSectionData(available=False)
    lo, hi = since.timestamp(), until.timestamp()
    alerts = []
    for line in lines:
        try:
            rec = json.loads(line)
            if not (float(rec["last"]) >= lo and float(rec["ts"]) <= hi):
                continue
            alerts.append(EdgeAlertInfo(
                kind=rec["kind"],
                ip=rec.get("ip") or "",
                raised_at=datetime.fromtimestamp(rec["ts"], tz=timezone.utc),
                last_seen_at=datetime.fromtimestamp(rec["last"], tz=timezone.utc),
                summary=rec["summary"],
                sites=rec.get("sites") or [],
                samples=rec.get("samples") or [],
            ))
        except (ValueError, KeyError, TypeError):
            continue
    alerts.sort(key=lambda a: a.raised_at, reverse=True)
    return EdgeAlertsSectionData(available=age < STALE_AFTER_S, alerts=alerts)


def _load_mailed(path: Path) -> dict[str, float]:
    try:
        data = json.loads(path.read_text())
        return {str(k): float(v) for k, v in data.items()}
    except FileNotFoundError:
        return {}
    except (OSError, ValueError, TypeError, AttributeError):
        logger.warning("Could not read %s, alerts may be mailed again", path, exc_info=True)
        return {}


def mail_new_edge_alerts() -> int:
    """Mail the alerts of the last 24 h not mailed yet, in one message.

    Also mails when the checks have stopped, at most once a day. What was
    mailed is kept in ``DATA_DIR``, so a restart doesn't repeat it, and is
    recorded only after the send: a failed one, or no SMTP or admins
    configured, is tried again next time.
    Returns the number of alerts mailed.
    """
    from weatherbrief.notify.admin_email import send_edge_alerts

    now = time.time()
    section = read_edge_alerts(
        datetime.fromtimestamp(now - _DAY_S, tz=timezone.utc),
        datetime.fromtimestamp(now, tz=timezone.utc),
    )
    path = paths.data_dir() / _MAILED_FILE
    mailed = _load_mailed(path) | _mailed_here

    # Keyed by the time it was raised: autoban raises an IP again only after 24 h
    # without it, and that is worth a new mail.
    new = {
        f"{int(a.raised_at.timestamp())}:{a.kind}:{a.ip}": a for a in section.alerts
    }
    new = {k: a for k, a in new.items() if k not in mailed}
    stopped = not section.available and now - mailed.get(_STOPPED_KEY, 0) >= _DAY_S
    if not new and not stopped:
        return 0

    if not send_edge_alerts(list(new.values()), watch_stopped=stopped):
        return 0

    _mailed_here.update(dict.fromkeys(new, now))
    if stopped:
        _mailed_here[_STOPPED_KEY] = now
    mailed = {k: t for k, t in (mailed | _mailed_here).items() if now - t < _MAILED_KEEP_S}
    try:
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(mailed))
        os.replace(tmp, path)
    except OSError:
        logger.error("Could not write %s: a restart will mail these alerts again", path, exc_info=True)
    return len(new)
