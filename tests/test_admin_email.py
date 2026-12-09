"""Admin-email identity matching (case-insensitive)."""

from __future__ import annotations


def test_get_admin_emails_lowercased(monkeypatch):
    monkeypatch.setenv("ADMIN_EMAILS", "Admin@Test.com,  Bob@X.IO ")
    from weatherbrief.notify.admin_email import get_admin_emails

    assert get_admin_emails() == ["admin@test.com", "bob@x.io"]


def test_is_admin_email_case_insensitive(monkeypatch):
    monkeypatch.setenv("ADMIN_EMAILS", "admin@test.com,bob@x.io")
    from weatherbrief.notify.admin_email import is_admin_email

    assert is_admin_email("ADMIN@Test.COM") is True
    assert is_admin_email("  bob@x.io  ") is True
    assert is_admin_email("nope@x.io") is False
    assert is_admin_email("") is False
    assert is_admin_email(None) is False


def test_is_admin_email_empty_config(monkeypatch):
    monkeypatch.delenv("ADMIN_EMAILS", raising=False)
    from weatherbrief.notify.admin_email import is_admin_email

    assert is_admin_email("anyone@x.io") is False


def _refusal(**kw):
    from flyfun_common.auth import SignupRefusal

    base = dict(
        reason="domain_day", provider="email", email="p3@club.example",
        email_domain="club.example", ip="203.0.113.9", created_count=2,
        limit=2, window_hours=24,
        created_emails=["p1@club.example", "p2@club.example"],
    )
    base.update(kw)
    return SignupRefusal(**base)


def test_signup_refused_alert_sent_to_admins(monkeypatch):
    from weatherbrief.notify import admin_email

    monkeypatch.setenv("ENVIRONMENT", "production")
    monkeypatch.setenv("ADMIN_EMAILS", "admin@example.com")
    monkeypatch.setattr(admin_email.SmtpConfig, "from_env", classmethod(
        lambda cls: type("C", (), {"from_address": "noreply@example.com"})()
    ))
    sent = []
    monkeypatch.setattr(admin_email, "send_message", lambda msg, cfg: sent.append(msg))

    admin_email.send_signup_refused_alert(_refusal())

    assert len(sent) == 1
    msg = sent[0]
    assert msg["To"] == "admin@example.com"
    assert "Signup refused" in msg["Subject"]
    plain = msg.get_payload()[0].get_payload()
    assert "203.0.113.9" in plain and "p3@club.example" in plain
    assert "p1@club.example, p2@club.example" in plain
    assert "FLYFUN_SIGNUP_ALLOWED_DOMAINS" in plain


def test_signup_refused_alert_logs_only_without_admins(monkeypatch):
    from weatherbrief.notify import admin_email

    monkeypatch.setenv("ENVIRONMENT", "production")
    monkeypatch.delenv("ADMIN_EMAILS", raising=False)
    sent = []
    monkeypatch.setattr(admin_email, "send_message", lambda msg, cfg: sent.append(msg))
    admin_email.send_signup_refused_alert(_refusal(reason="ip_limit"))
    assert sent == []
