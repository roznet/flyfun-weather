"""Edge alerts: the reader, the mail sent once per alert, and the digest's warning sign."""

from __future__ import annotations

import json
import os
import time
from datetime import datetime, timedelta, timezone

import pytest

from weatherbrief.models.verification import (
    AdminDigestData,
    EdgeAlertsSectionData,
    EdgeBansSectionData,
    SignupGroupInfo,
    SignupsSectionData,
)
from weatherbrief.notify import admin_digest_email, admin_email
from weatherbrief.tasks import edge_alerts

IP = "194.169.54.41"


@pytest.fixture
def alert_log(tmp_path, monkeypatch):
    (tmp_path / "autoban").mkdir()
    (tmp_path / "data").mkdir()
    monkeypatch.setenv("AUTOBAN_DIR", str(tmp_path / "autoban"))
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setattr(edge_alerts, "_mailed_here", {})
    log = tmp_path / "autoban" / "alerts.jsonl"
    log.write_text("")
    return log


@pytest.fixture
def sent(monkeypatch):
    monkeypatch.setenv("ENVIRONMENT", "production")
    monkeypatch.setenv("ADMIN_EMAILS", "admin@example.com")
    monkeypatch.setattr(admin_email.SmtpConfig, "from_env", classmethod(
        lambda cls: type("C", (), {"from_address": "noreply@example.com"})()
    ))
    out = []
    monkeypatch.setattr(admin_email, "send_message", lambda msg, cfg: out.append(msg))
    return out


def _alert(ip=IP, kind="refused_writes", raised_h=1.0, last_h=0.1, **kw):
    now = time.time()
    return {
        "ts": round(now - raised_h * 3600), "last": round(now - last_h * 3600),
        "kind": kind, "ip": ip, "count": 177, "sites": ["weather.flyfun.aero"],
        "summary": f"{ip} was refused on 177 different write actions",
        "samples": ["POST /api/<script>"], **kw,
    }


def _write(log, *alerts):
    log.write_text("".join(json.dumps(a) + "\n" for a in alerts) + "not json\n{}\n")


def _read():
    now = datetime.now(timezone.utc)
    return edge_alerts.read_edge_alerts(now - timedelta(hours=24), now)


def _plain(msg):
    return msg.get_payload()[0].get_payload(decode=True).decode()


def _html(msg):
    return msg.get_payload()[1].get_payload(decode=True).decode()


def test_reader_keeps_alerts_still_active_in_the_window(alert_log):
    _write(alert_log, _alert(), _alert("203.0.113.1", raised_h=72),
           _alert("203.0.113.2", raised_h=72, last_h=48))
    section = _read()
    assert section.available
    assert [a.ip for a in section.alerts] == [IP, "203.0.113.1"]


def test_reader_unavailable_when_missing_or_stale(alert_log):
    _write(alert_log, _alert())
    old = time.time() - edge_alerts.STALE_AFTER_S - 60
    os.utime(alert_log, (old, old))
    section = _read()
    assert not section.available and [a.ip for a in section.alerts] == [IP]
    alert_log.unlink()
    assert not _read().available


def test_each_alert_mailed_once(alert_log, sent):
    assert edge_alerts.mail_new_edge_alerts() == 0 and not sent

    _write(alert_log, _alert(), _alert(kind="oauth_apps"))
    assert edge_alerts.mail_new_edge_alerts() == 2
    [msg] = sent  # one message for both
    assert str(msg["Subject"]).count(IP) == 1 and "⚠️" in msg["Subject"]
    assert "177 different write actions" in _plain(msg)
    assert "&lt;script&gt;" in _html(msg) and "<script>" not in _html(msg)

    # Counts and last-seen move while the attack goes on: same alert.
    first = [json.loads(line) for line in alert_log.read_text().splitlines()[:2]]
    _write(alert_log, *({**a, "count": 500, "last": a["last"] + 60} for a in first))
    assert edge_alerts.mail_new_edge_alerts() == 0 and len(sent) == 1

    _write(alert_log, *first, _alert("203.0.113.7", raised_h=0.05))
    assert edge_alerts.mail_new_edge_alerts() == 1
    assert "203.0.113.7" in sent[1]["Subject"] and IP not in sent[1]["Subject"]


def test_failed_send_is_retried(alert_log, sent, monkeypatch):
    def boom(msg, cfg):
        raise OSError("smtp down")

    _write(alert_log, _alert())
    with monkeypatch.context() as m:
        m.setattr(admin_email, "send_message", boom)
        with pytest.raises(OSError):
            edge_alerts.mail_new_edge_alerts()
    assert edge_alerts.mail_new_edge_alerts() == 1 and len(sent) == 1


def test_stopped_checks_mailed_once_a_day(alert_log, sent):
    alert_log.unlink()
    for _ in range(3):
        edge_alerts.mail_new_edge_alerts()
    assert len(sent) == 1 and "stopped" in sent[0]["Subject"]

    state = edge_alerts.paths.data_dir() / edge_alerts._MAILED_FILE
    edge_alerts._mailed_here.clear()  # a restart: the file is what counts
    edge_alerts.mail_new_edge_alerts()
    assert len(sent) == 1
    edge_alerts._mailed_here.clear()
    state.write_text(json.dumps({edge_alerts._STOPPED_KEY: time.time() - 25 * 3600}))
    edge_alerts.mail_new_edge_alerts()
    assert len(sent) == 2


def test_not_recorded_as_mailed_without_admins(alert_log, sent, monkeypatch):
    _write(alert_log, _alert())
    monkeypatch.setenv("ADMIN_EMAILS", "")
    assert edge_alerts.mail_new_edge_alerts() == 0 and not sent
    monkeypatch.setenv("ADMIN_EMAILS", "admin@example.com")
    assert edge_alerts.mail_new_edge_alerts() == 1 and len(sent) == 1


def test_mailed_once_when_the_state_cannot_be_written(alert_log, sent, monkeypatch):
    def full(src, dst):
        raise OSError("disk full")

    _write(alert_log, _alert())
    monkeypatch.setattr(edge_alerts.os, "replace", full)
    assert edge_alerts.mail_new_edge_alerts() == 1
    assert edge_alerts.mail_new_edge_alerts() == 0 and len(sent) == 1


def test_alert_without_an_ip(alert_log, sent):
    rec = _alert(kind="reload_failed", summary="Caddy refused the block list")
    del rec["ip"]
    _write(alert_log, rec)
    assert edge_alerts.mail_new_edge_alerts() == 1
    assert "Edge protection problem" in sent[0]["Subject"]


def test_no_mail_in_dev(alert_log, sent, monkeypatch):
    monkeypatch.setenv("ENVIRONMENT", "development")
    _write(alert_log, _alert())
    edge_alerts.mail_new_edge_alerts()
    assert sent == []


def _digest(**kw):
    base = dict(edge_alerts=EdgeAlertsSectionData(available=True),
                edge_bans=EdgeBansSectionData(available=True))
    return AdminDigestData(**{**base, **kw})


def test_digest_warns_and_opens_with_the_reason(alert_log):
    quiet = _digest()
    assert "⚠️" not in admin_digest_email._subject(quiet)
    assert "To check" not in admin_digest_email._build_html(quiet)

    _write(alert_log, _alert())
    data = _digest(edge_alerts=_read())
    assert "⚠️" in admin_digest_email._subject(data)
    plain = admin_digest_email._build_plain(data)
    assert plain.index("TO CHECK") < plain.index("USERS")
    assert "177 different write actions" in plain
    assert "177 different write actions" in admin_digest_email._build_html(data)


def test_digest_warns_when_nobody_is_watching():
    data = _digest(edge_alerts=EdgeAlertsSectionData(available=False))
    assert "⚠️" in admin_digest_email._subject(data)
    assert "not running" in admin_digest_email._build_plain(data)


@pytest.mark.parametrize("created,refused,warns", [(2, 0, False), (3, 0, True), (2, 1, True)])
def test_digest_warns_on_signups_from_one_ip(created, refused, warns):
    group = SignupGroupInfo(key=IP, created=["a@x.io"] * created, refused=["b@x.io"] * refused)
    data = _digest(signups=SignupsSectionData(by_ip=[group]))
    assert ("⚠️" in admin_digest_email._subject(data)) is warns
