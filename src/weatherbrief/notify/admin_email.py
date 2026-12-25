"""Admin notification emails and user lifecycle emails.

Includes: new-user signup alerts (to admin), one-click approval,
and welcome emails (to user on approval).
"""

from __future__ import annotations

import hashlib
import hmac
import html
import logging
import os
import time
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from urllib.parse import urlencode

from weatherbrief.notify.email import SmtpConfig, send_message
from weatherbrief.privacy import mask_email

logger = logging.getLogger(__name__)

APPROVE_LINK_EXPIRY_SECONDS = 7 * 24 * 3600  # 7 days
# derive_secret() purpose of the key that signs approval links
APPROVE_LINK_KEY_PURPOSE = "weather-approve-link"


def get_admin_emails() -> list[str]:
    """Parse ADMIN_EMAILS env var (comma-separated). Returns empty list if unset.

    Addresses are lowercased so admin matching is case-insensitive — callers
    must compare against a lowercased user email (see ``is_admin_email``).
    """
    raw = os.environ.get("ADMIN_EMAILS", "")
    return [addr.strip().lower() for addr in raw.split(",") if addr.strip()]


def is_admin_email(email: str | None) -> bool:
    """Case-insensitive membership test for admin identity."""
    if not email:
        return False
    return email.strip().lower() in get_admin_emails()


def generate_approve_url(user_id: str, base_url: str) -> str:
    """Build an HMAC-signed one-click approval URL.

    The URL is valid for 7 days. The signature covers
    ``approve:{user_id}:{timestamp}`` using HMAC-SHA256, with the
    key ``one_click_approve`` checks: ``derive_secret(APPROVE_LINK_KEY_PURPOSE)``.
    """
    from flyfun_common.auth import derive_secret

    secret = derive_secret(APPROVE_LINK_KEY_PURPOSE)
    ts = str(int(time.time()))
    sig = hmac.new(
        secret.encode(), f"approve:{user_id}:{ts}".encode(), hashlib.sha256
    ).hexdigest()
    params = urlencode({"ts": ts, "sig": sig})
    return f"{base_url}/api/admin/approve/{user_id}?{params}"


def send_new_user_notification(
    email: str,
    name: str,
    user_id: str,
    base_url: str,
) -> None:
    """Notify all admin emails about a new user signup (auto-approved).

    In dev mode (no ADMIN_EMAILS set), logs instead.
    """
    from flyfun_common.auth import is_dev_mode

    admin_emails = get_admin_emails()

    if is_dev_mode() or not admin_emails:
        logger.info("New user signup (auto-approved): %s (%s)", mask_email(email), user_id)
        return

    try:
        smtp_config = SmtpConfig.from_env()
    except ValueError:
        logger.warning("SMTP not configured — cannot send admin notification for %s", mask_email(email))
        return

    admin_page_url = f"{base_url}/admin.html"

    subject = f"[FlyFun Weather] New user joined: {email}"
    html_body = f"""\
<html>
<body style="font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',sans-serif;font-size:14px;color:#1a1a2e;">
  <h2 style="margin:0 0 12px;">New User Joined</h2>
  <p>A new user has signed up and been automatically approved.</p>
  <table style="border-collapse:collapse;margin-bottom:16px;">
    <tr><td style="padding:4px 12px 4px 0;color:#6c757d;">Name</td><td>{html.escape(name)}</td></tr>
    <tr><td style="padding:4px 12px 4px 0;color:#6c757d;">Email</td><td>{html.escape(email)}</td></tr>
    <tr><td style="padding:4px 12px 4px 0;color:#6c757d;">User ID</td><td style="font-family:monospace;font-size:12px;">{html.escape(user_id)}</td></tr>
  </table>
  <p style="color:#6c757d;font-size:12px;">
    Manage users on the <a href="{html.escape(admin_page_url)}">admin page</a>.
  </p>
</body>
</html>"""

    plain_body = (
        f"New User Joined\n\n"
        f"A new user has signed up and been automatically approved.\n\n"
        f"Name: {name}\nEmail: {email}\nUser ID: {user_id}\n\n"
        f"Admin page: {admin_page_url}\n"
    )

    msg = MIMEMultipart("alternative")
    msg["Subject"] = subject
    msg["From"] = smtp_config.from_address
    msg["To"] = ", ".join(admin_emails)
    msg.attach(MIMEText(plain_body, "plain"))
    msg.attach(MIMEText(html_body, "html"))

    logger.info(
        "Sending admin notification for new user %s to %s",
        mask_email(email), mask_email(admin_emails),
    )
    send_message(msg, smtp_config)
    logger.info("Admin notification sent for %s", mask_email(email))


def send_welcome_email(
    email: str,
    name: str,
    base_url: str,
) -> None:
    """Send a welcome email to a newly approved user.

    In dev mode or if SMTP is not configured, logs instead of sending.
    """
    from flyfun_common.auth import is_dev_mode

    if is_dev_mode():
        logger.info("Welcome email (dev mode, not sent): %s", mask_email(email))
        return

    try:
        smtp_config = SmtpConfig.from_env()
    except ValueError:
        logger.warning("SMTP not configured — cannot send welcome email to %s", mask_email(email))
        return

    esc_name = html.escape(name or "there")
    site_url = html.escape(base_url)
    help_url = html.escape(f"{base_url}/help.html")

    subject = "[FlyFun Weather] Welcome!"
    html_body = f"""\
<html>
<body style="font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',sans-serif;font-size:14px;color:#1a1a2e;max-width:560px;">
  <h2 style="margin:0 0 12px;">Welcome to FlyFun Weather, {esc_name}!</h2>
  <p>You can now sign in and start using FlyFun Weather
     for your flight weather planning.</p>
  <div style="margin:20px 0;">
    <a href="{site_url}"
       style="display:inline-block;padding:10px 24px;background:#2563eb;color:#fff;
              border-radius:6px;text-decoration:none;font-weight:600;">
      Go to FlyFun Weather
    </a>
  </div>
  <p>Before your first flight, we recommend reviewing the
     <a href="{help_url}" style="color:#2563eb;font-weight:500;">Help &amp; Guide</a>
     to get the most out of the briefings.</p>
  <hr style="border:none;border-top:1px solid #eee;margin:20px 0;">
  <p style="color:#6c757d;font-size:13px;">
    FlyFun Weather is still in active development.
    Please review your briefings carefully and don't hesitate to share feedback
    or report any issues you encounter.
  </p>
</body>
</html>"""

    plain_body = (
        f"Welcome to FlyFun Weather, {name or 'there'}!\n\n"
        f"You can now sign in and start using FlyFun Weather\n"
        f"for your flight weather planning.\n\n"
        f"Sign in: {base_url}\n\n"
        f"We recommend reviewing the Help & Guide before your first flight:\n"
        f"{base_url}/help.html\n\n"
        f"---\n"
        f"FlyFun Weather is still in active development.\n"
        f"Please review your briefings carefully and don't hesitate to\n"
        f"share feedback or report any issues you encounter.\n"
    )

    msg = MIMEMultipart("alternative")
    msg["Subject"] = subject
    msg["From"] = smtp_config.from_address
    msg["To"] = email
    msg.attach(MIMEText(plain_body, "plain"))
    msg.attach(MIMEText(html_body, "html"))

    logger.info("Sending welcome email to %s", mask_email(email))
    send_message(msg, smtp_config)
    logger.info("Welcome email sent to %s", mask_email(email))


CATEGORY_LABELS = {
    "data_issue": "Briefing Data Issue",
    "too_conservative": "Briefing Too Conservative",
    "too_optimistic": "Briefing Too Optimistic",
    "incorrect_interpretation": "Briefing Incorrect Interpretation",
    "other": "Other Bug/Issue",
    "digest_rating": "Digest Rating",
    "highlight_rating": "Live highlight rating",
}

CLIENT_LABELS = {"ios": "iOS app", "web": "Web", "other": "Other"}


def send_feedback_notification(
    user_email: str,
    user_name: str,
    flight_id: str,
    pack_timestamp: str,
    category: str,
    comment: str,
    base_url: str,
    sentiment: str | None = None,
    client: str | None = None,
    rated_text: str | None = None,
) -> None:
    """Notify admins when a user submits feedback.

    ``sentiment`` ('up'/'down') marks a quick digest thumb rating; it gives
    the email a distinct subject so thumb ratings are easy to recognise and
    filter apart from detailed feedback. ``client`` ('ios'/'web'/'other') says
    which surface it came from; the row is omitted when unknown.
    ``rated_text`` is the line a live-highlight rating is about (#697), quoted
    above the comment since the highlight is regenerated later. In dev mode
    (no ADMIN_EMAILS set), logs instead.
    """
    from flyfun_common.auth import is_dev_mode

    admin_emails = get_admin_emails()

    if is_dev_mode() or not admin_emails:
        logger.info("Feedback from %s: [%s] %s", mask_email(user_email), category, comment)
        return

    try:
        smtp_config = SmtpConfig.from_env()
    except ValueError:
        logger.warning("SMTP not configured — cannot send feedback notification")
        return

    category_label = CATEGORY_LABELS.get(category, category)
    client_label = CLIENT_LABELS.get(client or "", client or "")
    client_row = (
        '<tr><td style="padding:4px 12px 4px 0;color:#6c757d;">Client</td>'
        f"<td>{html.escape(client_label)}</td></tr>"
        if client_label
        else ""
    )

    if pack_timestamp:
        briefing_url = (
            f"{base_url}/briefing.html?flight={flight_id}&t={pack_timestamp}"
        )
    else:
        briefing_url = f"{base_url}/briefing.html?flight={flight_id}"

    rated_block = (
        '<p style="margin:0 0 4px;color:#6c757d;">Rated line</p>'
        '<blockquote style="margin:0 0 16px;padding:8px 12px;border-left:3px solid #dee2e6;">'
        f"{html.escape(rated_text)}</blockquote>\n  "
        if rated_text
        else ""
    )

    if sentiment in ("up", "down"):
        thumb = "👍" if sentiment == "up" else "👎"
        rating_label = "Live highlight rating" if category == "highlight_rating" else "Digest rating"
        subject = f"[FlyFun Weather] {thumb} {rating_label}"
        heading = f"{thumb} {rating_label}"
    else:
        subject = f"[FlyFun Weather] Feedback: {category_label}"
        heading = "User Feedback"
    html_body = f"""\
<html>
<body style="font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',sans-serif;font-size:14px;color:#1a1a2e;">
  <h2 style="margin:0 0 12px;">{heading}</h2>
  <table style="border-collapse:collapse;margin-bottom:16px;">
    <tr><td style="padding:4px 12px 4px 0;color:#6c757d;">From</td><td>{html.escape(user_name)} ({html.escape(user_email)})</td></tr>
    <tr><td style="padding:4px 12px 4px 0;color:#6c757d;">Category</td><td>{html.escape(category_label)}</td></tr>
    {client_row}
    <tr><td style="padding:4px 12px 4px 0;color:#6c757d;">Flight</td><td style="font-family:monospace;font-size:12px;">{html.escape(flight_id)}</td></tr>
  </table>
  {rated_block}<div style="background:#f8f9fa;border:1px solid #dee2e6;border-radius:6px;padding:12px;margin-bottom:16px;">
    {html.escape(comment).replace(chr(10), '<br>')}
  </div>
  <p>
    <a href="{html.escape(briefing_url)}" style="color:#2563eb;font-weight:500;">View Briefing</a>
    &nbsp;&middot;&nbsp;
    <a href="{html.escape(base_url + '/admin.html')}" style="color:#2563eb;">Admin Page</a>
  </p>
</body>
</html>"""

    plain_body = (
        f"{heading}\n\n"
        f"From: {user_name} ({user_email})\n"
        f"Category: {category_label}\n"
        + (f"Client: {client_label}\n" if client_label else "")
        + f"Flight: {flight_id}\n\n"
        + (f"Rated line:\n{rated_text}\n\n" if rated_text else "")
        + f"Comment:\n{comment}\n\n"
        f"Briefing: {briefing_url}\n"
        f"Admin page: {base_url}/admin.html\n"
    )

    msg = MIMEMultipart("alternative")
    msg["Subject"] = subject
    msg["From"] = smtp_config.from_address
    msg["To"] = ", ".join(admin_emails)
    msg.attach(MIMEText(plain_body, "plain"))
    msg.attach(MIMEText(html_body, "html"))

    logger.info("Sending feedback notification to %s", mask_email(admin_emails))
    send_message(msg, smtp_config)
    logger.info("Feedback notification sent")


def send_feedback_reply(
    to_email: str,
    user_name: str,
    reply_text: str,
    original_comment: str,
    category: str,
    base_url: str,
    flight_id: str = "",
    pack_timestamp: str = "",
) -> None:
    """Send a reply to the user's feedback via email.

    Works with Apple Private Relay addresses (standard SMTP delivery).
    If *flight_id* is provided, includes a link to the specific briefing.
    In dev mode or if SMTP is not configured, logs instead of sending.
    """
    from flyfun_common.auth import is_dev_mode

    if is_dev_mode():
        logger.info("Feedback reply (dev mode, not sent) to %s: %s", mask_email(to_email), reply_text[:100])
        return

    try:
        smtp_config = SmtpConfig.from_env()
    except ValueError:
        logger.warning("SMTP not configured — cannot send feedback reply to %s", mask_email(to_email))
        return

    category_label = CATEGORY_LABELS.get(category, category)
    esc_name = html.escape(user_name or "there")
    esc_reply = html.escape(reply_text).replace(chr(10), "<br>")
    esc_comment = html.escape(original_comment).replace(chr(10), "<br>")
    site_url = html.escape(base_url)

    # Build briefing link if we have a flight
    if flight_id:
        if pack_timestamp:
            briefing_url = f"{base_url}/briefing.html?flight={flight_id}&t={pack_timestamp}"
        else:
            briefing_url = f"{base_url}/briefing.html?flight={flight_id}"
        briefing_link_html = f'<a href="{html.escape(briefing_url)}" style="color:#2563eb;">View your briefing</a>'
        briefing_link_plain = f"View your briefing: {briefing_url}"
    else:
        briefing_link_html = ""
        briefing_link_plain = ""

    subject = f"[FlyFun Weather] Re: Your feedback — {category_label}"
    html_body = f"""\
<html>
<body style="font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',sans-serif;font-size:14px;color:#1a1a2e;max-width:560px;">
  <p>Hi {esc_name},</p>
  <p>Thank you for your feedback. Here is our response:</p>
  <div style="background:#f0f4ff;border-left:4px solid #2563eb;padding:12px 16px;margin:16px 0;border-radius:0 6px 6px 0;">
    {esc_reply}
  </div>
  <p style="color:#6c757d;font-size:13px;margin-top:24px;">Your original feedback ({html.escape(category_label)}):</p>
  <div style="background:#f8f9fa;border:1px solid #dee2e6;border-radius:6px;padding:12px;margin-bottom:16px;color:#6c757d;font-size:13px;">
    {esc_comment}
  </div>
  <hr style="border:none;border-top:1px solid #eee;margin:20px 0;">
  <p style="color:#6c757d;font-size:12px;">
    {briefing_link_html + ' &middot; ' if briefing_link_html else ''}<a href="{site_url}" style="color:#2563eb;">FlyFun Weather</a>
  </p>
</body>
</html>"""

    plain_body = (
        f"Hi {user_name or 'there'},\n\n"
        f"Thank you for your feedback. Here is our response:\n\n"
        f"{reply_text}\n\n"
        f"---\n"
        f"Your original feedback ({category_label}):\n"
        f"{original_comment}\n\n"
        + (f"{briefing_link_plain}\n" if briefing_link_plain else "")
        + f"---\n"
        f"FlyFun Weather — {base_url}\n"
    )

    msg = MIMEMultipart("alternative")
    msg["Subject"] = subject
    msg["From"] = smtp_config.from_address
    msg["To"] = to_email
    msg.attach(MIMEText(plain_body, "plain"))
    msg.attach(MIMEText(html_body, "html"))

    logger.info("Sending feedback reply to %s", mask_email(to_email))
    send_message(msg, smtp_config)
    logger.info("Feedback reply sent to %s", mask_email(to_email))


_SIGNUP_REASON_TEXT = {
    "ip_limit": "too many new accounts from one IP",
    "domain_day": "too many new accounts on a non-standard email domain (24 h)",
    "domain_week": "too many new accounts on a non-standard email domain (7 days)",
    "disposable": "disposable email domain",
}


def send_signup_refused_alert(refusal) -> None:
    """Tell the admins that the signup limits refused a new account.

    ``refusal`` is a ``flyfun_common.auth.SignupRefusal``. flyfun-common calls
    this at most once per IP / domain per 24 h; later refusals show up in the
    admin digest. A club or company domain tripping the domain limit can be
    allowlisted with FLYFUN_SIGNUP_ALLOWED_DOMAINS on the droplet.
    """
    from flyfun_common.auth import is_dev_mode

    reason = _SIGNUP_REASON_TEXT.get(refusal.reason, refusal.reason)
    admin_emails = get_admin_emails()
    if is_dev_mode() or not admin_emails:
        logger.info(
            "Signup refused (%s): domain=%s ip=%s", refusal.reason,
            refusal.email_domain, refusal.ip,
        )
        return
    try:
        smtp_config = SmtpConfig.from_env()
    except ValueError:
        logger.warning("SMTP not configured — cannot send signup-refused alert")
        return

    rows = [
        ("Reason", reason),
        ("Refused email", refusal.email or "(none)"),
        ("Provider", refusal.provider),
        ("IP", refusal.ip or "(unknown)"),
        ("Domain", refusal.email_domain or "(none)"),
    ]
    if refusal.limit:
        rows.append((
            "Count",
            f"{refusal.created_count} created in {refusal.window_hours} h "
            f"(limit {refusal.limit})",
        ))
    if refusal.created_emails:
        rows.append(("Already created", ", ".join(refusal.created_emails)))
    domain_hint = refusal.reason in ("domain_day", "domain_week")
    hint = (
        "If this is a legitimate club or company domain, add it to "
        "FLYFUN_SIGNUP_ALLOWED_DOMAINS on the server."
        if domain_hint else
        "Further refusals for the same IP or domain today are not emailed; "
        "they appear in the admin digest."
    )

    subject = f"[FlyFun Weather] Signup refused: {reason}"
    cells = "".join(
        f'<tr><td style="padding:4px 12px 4px 0;color:#6c757d;">{html.escape(k)}</td>'
        f"<td>{html.escape(v)}</td></tr>"
        for k, v in rows
    )
    html_body = f"""\
<html>
<body style="font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',sans-serif;font-size:14px;color:#1a1a2e;">
  <h2 style="margin:0 0 12px;">Signup refused</h2>
  <p>The signup limits refused a new account.</p>
  <table style="border-collapse:collapse;margin-bottom:16px;">{cells}</table>
  <p style="color:#6c757d;font-size:12px;">{html.escape(hint)}</p>
</body>
</html>"""
    plain_body = (
        "Signup refused\n\nThe signup limits refused a new account.\n\n"
        + "".join(f"{k}: {v}\n" for k, v in rows)
        + f"\n{hint}\n"
    )

    msg = MIMEMultipart("alternative")
    msg["Subject"] = subject
    msg["From"] = smtp_config.from_address
    msg["To"] = ", ".join(admin_emails)
    msg.attach(MIMEText(plain_body, "plain"))
    msg.attach(MIMEText(html_body, "html"))
    send_message(msg, smtp_config)
    logger.info("Signup-refused alert sent (%s)", refusal.reason)


def send_edge_alerts(alerts, *, watch_stopped: bool = False) -> bool:
    """Tell the admins at once that an attacker got further than a scanner.

    ``alerts`` are ``EdgeAlertInfo``; ``watch_stopped`` says the checks
    themselves are not running. ``tasks.edge_alerts`` calls this once per alert.
    Returns True once sent. In dev mode, or with no admins or SMTP, logs only and
    returns False. A failed send raises.
    """
    from flyfun_common.auth import is_dev_mode

    summaries = [a.summary for a in alerts]
    if watch_stopped:
        summaries.append(
            "The attack checks on the server are not running: autoban has not "
            "updated alerts.jsonl for 30 minutes or more"
        )
    logger.warning("Edge alerts: %s", "; ".join(summaries))
    admin_emails = get_admin_emails()
    if is_dev_mode() or not admin_emails:
        return False
    try:
        smtp_config = SmtpConfig.from_env()
    except ValueError:
        logger.warning("SMTP not configured — cannot send edge alerts")
        return False

    ips = list(dict.fromkeys(a.ip for a in alerts if a.ip))
    if ips:
        what = ", ".join(ips[:3]) + (f" and {len(ips) - 3} more" if len(ips) > 3 else "")
        subject = f"[FlyFun] ⚠️ Possible attack: {what}"
    elif alerts:
        subject = "[FlyFun] ⚠️ Edge protection problem"
    else:
        subject = "[FlyFun] ⚠️ Attack checks stopped"

    plain, cells = [], []
    for a in alerts:
        seen = f"{a.raised_at:%m-%d %H:%M} UTC" + (f", {', '.join(a.sites)}" if a.sites else "")
        plain += [f"- {a.summary}", f"  {seen}", *(f"    {s}" for s in a.samples)]
        cells.append(
            f"<li><strong>{html.escape(a.summary)}</strong><br>"
            f'<span style="color:#6c757d;">{html.escape(seen)}</span>'
            + "".join(f"<br><code>{html.escape(s)}</code>" for s in a.samples)
            + "</li>"
        )
    if watch_stopped:
        plain.append(f"- {summaries[-1]}")
        cells.append(f"<li><strong>{html.escape(summaries[-1])}</strong></li>")
    hint = (
        "The requests shown were chosen by the attacker: don't open them. "
        "What to do: digitalocean repo, shared-infra/caddy/README.md, \"Edge alerts\"."
    )
    html_body = f"""\
<html>
<body style="font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',sans-serif;font-size:14px;color:#1a1a2e;">
  <h2 style="margin:0 0 12px;">To check now</h2>
  <ul style="padding-left:18px;">{"".join(cells)}</ul>
  <p style="color:#6c757d;font-size:12px;">{html.escape(hint)}</p>
</body>
</html>"""

    msg = MIMEMultipart("alternative")
    msg["Subject"] = subject
    msg["From"] = smtp_config.from_address
    msg["To"] = ", ".join(admin_emails)
    msg.attach(MIMEText("To check now\n\n" + "\n".join(plain) + f"\n\n{hint}\n", "plain"))
    msg.attach(MIMEText(html_body, "html"))
    send_message(msg, smtp_config)
    logger.info("Edge alert mail sent (%d alerts)", len(alerts))
    return True


def send_llm_budget_alert(spent_usd: float, budget_usd: float) -> None:
    """Tell the admins the service-wide daily LLM budget has been reached.

    Sent at most once per UTC day by ``api.limits``. From then until midnight
    UTC, non-admin AI generation (briefing summaries, trip summaries, live
    highlights) is skipped. In dev mode, or with no admins or SMTP, logs only.
    """
    from flyfun_common.auth import is_dev_mode

    admin_emails = get_admin_emails()
    if is_dev_mode() or not admin_emails:
        logger.warning("Daily LLM budget reached: $%.2f of $%.2f", spent_usd, budget_usd)
        return
    try:
        smtp_config = SmtpConfig.from_env()
    except ValueError:
        logger.warning("SMTP not configured — cannot send LLM budget alert")
        return

    subject = f"[FlyFun Weather] Daily AI budget reached (${spent_usd:.2f} of ${budget_usd:.2f})"
    plain_body = (
        "Daily AI budget reached\n\n"
        f"LLM spend today (UTC): ${spent_usd:.2f}\n"
        f"Budget (WB_LLM_DAILY_BUDGET_USD): ${budget_usd:.2f}\n\n"
        "Until midnight UTC, AI summaries for non-admin users are skipped; "
        "briefings themselves still run. Raise WB_LLM_DAILY_BUDGET_USD and "
        "restart to lift it, or check the admin cost page for who is spending.\n"
    )
    html_body = (
        "<html><body style=\"font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',sans-serif;"
        "font-size:14px;color:#1a1a2e;\">"
        "<h2 style=\"margin:0 0 12px;\">Daily AI budget reached</h2>"
        f"<p>LLM spend today (UTC): <b>${spent_usd:.2f}</b><br>"
        f"Budget (<code>WB_LLM_DAILY_BUDGET_USD</code>): <b>${budget_usd:.2f}</b></p>"
        "<p>Until midnight UTC, AI summaries for non-admin users are skipped; "
        "briefings themselves still run.</p></body></html>"
    )
    msg = MIMEMultipart("alternative")
    msg["Subject"] = subject
    msg["From"] = smtp_config.from_address
    msg["To"] = ", ".join(admin_emails)
    msg.attach(MIMEText(plain_body, "plain"))
    msg.attach(MIMEText(html_body, "html"))
    send_message(msg, smtp_config)
    logger.info("LLM budget alert sent")
