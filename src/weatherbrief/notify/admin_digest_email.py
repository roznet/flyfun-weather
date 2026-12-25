"""Unified admin daily digest email — HTML + plain text.

A broad daily status email: users and flights & briefings over the last
24h and 7 days, after anything to check (the ⚠️ in the subject),
then donations, edge IP bans (last 24h), flight debriefs
(with thumb ratings) and performance/resources over the period.
"""

from __future__ import annotations

import html
import logging
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText

from weatherbrief.models.verification import (
    AdminDigestData,
    FlightsBriefingsSectionData,
    RatingCount,
    SignupGroupInfo,
    SignupsSectionData,
    UsersSectionData,
)
from weatherbrief.notify.email import SmtpConfig, send_message

logger = logging.getLogger(__name__)

_FONT = "-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,sans-serif"

_STYLE_BASE = (
    f"font-family:{_FONT}; font-size:14px; color:#1a1a1a; "
    "max-width:640px; margin:0 auto; padding:16px;"
)

_STYLE_TABLE = (
    "border-collapse:collapse; width:100%; font-size:13px; "
    "font-variant-numeric:tabular-nums;"
)

_STYLE_TH = (
    "border:1px solid #ddd; padding:6px 8px; background:#f5f5f5; "
    "text-align:left; font-weight:600;"
)

_STYLE_TD = "border:1px solid #ddd; padding:6px 8px; text-align:left;"

_STYLE_METRIC = (
    "display:inline-block; text-align:center; padding:8px 16px; "
    "background:#f8f9fa; border-radius:6px; margin:4px;"
)

_STYLE_SECTION = "margin:20px 0 8px; font-size:15px;"


def _fmt_bytes(b: int) -> str:
    if b < 1024:
        return f"{b} B"
    if b < 1024 * 1024:
        return f"{b / 1024:.0f} KB"
    if b < 1024 * 1024 * 1024:
        return f"{b / (1024 * 1024):.0f} MB"
    return f"{b / (1024 * 1024 * 1024):.1f} GB"


def _fmt_tokens(n: int) -> str:
    if n < 1000:
        return str(n)
    if n < 1_000_000:
        return f"{n / 1000:.1f}K"
    return f"{n / 1_000_000:.2f}M"


# ---------------------------------------------------------------------------
# HTML builder
# ---------------------------------------------------------------------------


def _metric_pill(label: str, value: str) -> str:
    return (
        f'<div style="{_STYLE_METRIC}">'
        f'<div style="font-size:20px; font-weight:700;">{value}</div>'
        f'<div style="font-size:11px; color:#666;">{label}</div>'
        f"</div>"
    )


_RATING_LABELS = {"digest": "Digest", "live_highlight": "Observed highlight"}


def _window_rows(
    data: AdminDigestData,
) -> list[tuple[str, UsersSectionData, FlightsBriefingsSectionData]]:
    return [
        ("Last 24h", data.users, data.flights_briefings),
        ("Last 7 days", data.users_7d, data.flights_briefings_7d),
    ]


def _users_cells(u: UsersSectionData) -> list[str]:
    return [str(u.new_user_count), str(u.active_user_count), str(u.total_user_count)]


def _flights_cells(fb: FlightsBriefingsSectionData) -> list[str]:
    return [
        str(fb.new_flights), str(fb.total_briefings),
        str(fb.manual_briefings), str(fb.auto_briefings),
    ]


def _ratings_text(ratings: list[RatingCount], up: str, down: str, sep: str) -> str:
    return sep.join(
        f"{_RATING_LABELS.get(r.target, r.target)} {up} {r.up} {down} {r.down}"
        for r in ratings
    )


def _sites_text(sites: dict[str, int]) -> str:
    """`{"weather.flyfun.aero": 70, "mcp.flyfun.aero": 5}` -> `weather 70, mcp 5`."""
    ranked = sorted(sites.items(), key=lambda kv: -kv[1])
    return ", ".join(f"{name.split('.', 1)[0]} {n}" for name, n in ranked) or "—"


def _html_table(headers: list[str], rows: list[list[str]]) -> str:
    p = [f'<table style="{_STYLE_TABLE}"><tr>']
    for i, h_ in enumerate(headers):
        align = "" if i == 0 else " text-align:right;"
        p.append(f'<th style="{_STYLE_TH}{align}">{h_}</th>')
    p.append("</tr>")
    for row in rows:
        p.append("<tr>")
        for i, cell in enumerate(row):
            style = "font-weight:600;" if i == 0 else "text-align:right;"
            p.append(f'<td style="{_STYLE_TD} {style}">{cell}</td>')
        p.append("</tr>")
    p.append("</table>")
    return "".join(p)


def _signup_group_text(g: SignupGroupInfo) -> str:
    parts = [f"{len(g.created)} created"]
    if g.refused:
        parts.append(f"{len(g.refused)} refused")
    emails = g.created + [f"{e} (refused)" for e in g.refused]
    return f"{g.key}: {', '.join(parts)} -- {', '.join(emails)}"


def _signup_lines(sg: SignupsSectionData) -> list[str]:
    """Signup watch lines, shared by the HTML and plain builders."""
    if not sg.available:
        return ["Signup log not available (see the server log)."]
    lines = []
    if sg.refused_count:
        lines.append(f"Refused signups: {sg.refused_count}")
    lines += [f"Same IP -- {_signup_group_text(g)}" for g in sg.by_ip]
    lines += [f"Non-standard domain -- {_signup_group_text(g)}" for g in sg.by_domain]
    if sg.scripted:
        lines.append("Scripted-looking: " + ", ".join(sg.scripted))
    return lines


def _build_html(data: AdminDigestData) -> str:
    p: list[str] = []
    label = data.period_label or "Daily"
    windows = _window_rows(data)

    p.append(f'<div style="{_STYLE_BASE}">')
    p.append(
        f'<h2 style="margin:0 0 16px; font-size:18px;">'
        f"FlyFun Admin Digest &mdash; {html.escape(label)}</h2>"
    )

    # --- To check ---
    if warnings := _warnings(data):
        p.append(
            '<div style="margin:0 0 16px; padding:8px 12px; background:#fef3c7; '
            'border-radius:6px; color:#92400e;"><strong>&#9888;&#65039; To check</strong>'
            '<ul style="margin:4px 0 0; padding-left:18px;">'
        )
        p += [f"<li>{html.escape(w)}</li>" for w in warnings]
        p.append("</ul></div>")

    # --- Users ---
    p.append(f'<h3 style="{_STYLE_SECTION}">Users</h3>')
    p.append(_html_table(
        ["", "New", "Active", "Total"],
        [[w, *_users_cells(u)] for w, u, _ in windows],
    ))
    u = data.users
    if u.new_users:
        p.append('<div style="margin:8px 0; font-size:12px; color:#555;">')
        names = [
            f"{html.escape(nu.display_name or nu.email)}"
            for nu in u.new_users
        ]
        p.append("New in last 24h: " + ", ".join(names))
        p.append("</div>")
    if not data.signups.is_empty:
        p.append(f'<h3 style="{_STYLE_SECTION}">Signup watch (last 24h)</h3>')
        p.append('<ul style="margin:4px 0; padding-left:18px; font-size:12px; color:#555;">')
        for line in _signup_lines(data.signups):
            p.append(f"<li>{html.escape(line)}</li>")
        p.append("</ul>")

    # --- Flights & Briefings ---
    p.append(f'<h3 style="{_STYLE_SECTION}">Flights &amp; Briefings</h3>')
    p.append(_html_table(
        ["", "New flights", "Briefings", "Manual", "Auto"],
        [[w, *_flights_cells(fb)] for w, _, fb in windows],
    ))
    fb = data.flights_briefings
    p.append('<div style="margin:8px 0; font-size:12px; color:#555;">')
    p.append(
        f"Last 24h &mdash; "
        f"Single-briefing flights: {fb.flights_single_briefing} &middot; "
        f"Refreshed flights: {fb.flights_refreshed} &middot; "
        f"GRAMET: {fb.gramet_count} &middot; "
        f"LLM digest: {fb.digest_count}"
    )
    p.append("</div>")

    # --- Donations ---
    don = data.donations
    p.append(f'<h3 style="{_STYLE_SECTION}">Donations</h3>')
    if don.count > 0:
        p.append("<div>")
        p.append(_metric_pill("Donations", str(don.count)))
        p.append(_metric_pill("Total", f"${don.total_usd:.2f}"))
        p.append("</div>")
        p.append(f'<table style="{_STYLE_TABLE}">')
        p.append("<tr>")
        for h_ in ("Donor", "Amount", "USD", "Type"):
            p.append(f'<th style="{_STYLE_TH}">{h_}</th>')
        p.append("</tr>")
        for d_ in don.donations:
            charged = f"{d_.amount:.2f} {html.escape(d_.currency)}"
            kind = "recurring" if d_.recurring else "one-time"
            p.append("<tr>")
            p.append(f'<td style="{_STYLE_TD}">{html.escape(d_.donor or "anonymous")}</td>')
            p.append(f'<td style="{_STYLE_TD}">{charged}</td>')
            p.append(f'<td style="{_STYLE_TD}">${d_.amount_usd:.2f}</td>')
            p.append(f'<td style="{_STYLE_TD}">{kind}</td>')
            p.append("</tr>")
        p.append("</table>")
    else:
        p.append('<p style="color:#666; font-style:italic;">No donations in this period.</p>')

    # --- Edge bans ---
    eb = data.edge_bans
    p.append(f'<h3 style="{_STYLE_SECTION}">Edge Bans (last 24h)</h3>')
    if eb.bans:
        p.append(
            '<p style="margin:0 0 8px; color:#555;">'
            f"{len(eb.bans)} IP{'s' if len(eb.bans) != 1 else ''} "
            "banned at the edge for scanning (routine).</p>"
        )
        p.append(_html_table(
            ["IP", "First ban (UTC)", "Ban", "Errors", "Sites"],
            [[
                html.escape(b.ip) + (" (repeat)" if b.repeat else ""),
                b.first_banned_at.strftime("%m-%d %H:%M"),
                f"{b.hours} h",
                f"{b.errors}/{b.requests}",
                html.escape(_sites_text(b.sites)),
            ] for b in eb.bans],
        ))
    elif eb.available:
        p.append('<p style="color:#666; font-style:italic;">No IPs banned.</p>')
    else:
        p.append('<p style="color:#666; font-style:italic;">Ban log not available.</p>')

    # --- Debriefs ---
    db_ = data.debriefs
    p.append(f'<h3 style="{_STYLE_SECTION}">Flight Debriefs</h3>')
    if db_.total_count > 0:
        p.append("<div>")
        p.append(_metric_pill("Debriefed", str(db_.total_count)))
        p.append(_metric_pill("Flown", str(db_.flown_count)))
        p.append(_metric_pill("Cancelled", str(db_.cancelled_count)))
        if db_.monitoring_count:
            p.append(_metric_pill("Monitoring", str(db_.monitoring_count)))
        p.append("</div>")

        if db_.recent:
            p.append(f'<table style="{_STYLE_TABLE}">')
            p.append("<tr>")
            for h_ in ("Route", "Decision", "Reasons", "Note"):
                p.append(f'<th style="{_STYLE_TH}">{h_}</th>')
            p.append("</tr>")
            for r_ in db_.recent:
                p.append("<tr>")
                p.append(
                    f'<td style="{_STYLE_TD} font-weight:600;">'
                    f"{html.escape(r_.route_name)}</td>"
                )
                p.append(f'<td style="{_STYLE_TD}">{html.escape(r_.decision)}</td>')
                p.append(f'<td style="{_STYLE_TD}">{html.escape(r_.summary)}</td>')
                p.append(
                    f'<td style="{_STYLE_TD} color:#555;">{html.escape(r_.note)}</td>'
                )
                p.append("</tr>")
            p.append("</table>")
    else:
        p.append('<p style="color:#666; font-style:italic;">No debriefs in this period.</p>')
    if db_.ratings:
        p.append('<div style="margin:8px 0; font-size:12px; color:#555;">')
        p.append("Thumbs: " + _ratings_text(
            db_.ratings, "&#128077;", "&#128078;", " &middot; ",
        ))
        p.append("</div>")

    # --- Performance & Resources ---
    perf = data.performance
    p.append(f'<h3 style="{_STYLE_SECTION}">Performance &amp; Resources</h3>')
    p.append(f'<table style="{_STYLE_TABLE}">')
    rows = [
        ("Total cost", f"${perf.total_cost_usd:.4f}"),
        ("LLM tokens", f"{_fmt_tokens(perf.total_llm_input_tokens)} in / "
                       f"{_fmt_tokens(perf.total_llm_output_tokens)} out"),
        ("Disk usage", _fmt_bytes(perf.total_disk_bytes)),
    ]
    if perf.avg_elapsed_seconds is not None:
        rows.append(("Avg briefing time", f"{perf.avg_elapsed_seconds:.1f}s"))
    if perf.avg_queue_wait_seconds is not None:
        rows.append(("Avg queue wait", f"{perf.avg_queue_wait_seconds:.1f}s"))
    if perf.briefing_count_for_perf > 0:
        rows.append(("Sample size", str(perf.briefing_count_for_perf)))

    for label_text, value in rows:
        p.append(
            f"<tr>"
            f'<td style="{_STYLE_TD} font-weight:600; width:40%;">{label_text}</td>'
            f'<td style="{_STYLE_TD}">{value}</td>'
            f"</tr>"
        )
    p.append("</table>")

    # Footer
    p.append(
        '<p style="font-size:11px; color:#999; margin-top:24px;">'
        "Generated by FlyFun Weather</p>"
    )
    p.append("</div>")
    return "".join(p)


# ---------------------------------------------------------------------------
# Plain text builder
# ---------------------------------------------------------------------------


def _plain_table(headers: list[str], rows: list[list[str]]) -> list[str]:
    widths = [
        max(len(r[i]) for r in [headers, *rows]) for i in range(len(headers))
    ]
    out = []
    for r in [headers, *rows]:
        cells = [r[0].ljust(widths[0])] + [
            c.rjust(w) for c, w in zip(r[1:], widths[1:])
        ]
        out.append("  " + "  ".join(cells))
    return out


def _build_plain(data: AdminDigestData) -> str:
    lines: list[str] = []
    label = data.period_label or "Daily"
    windows = _window_rows(data)
    lines.append(f"FlyFun Admin Digest -- {label}")
    lines.append("=" * 50)
    lines.append("")

    # To check
    if warnings := _warnings(data):
        lines.append("TO CHECK")
        lines.extend(f"  - {w}" for w in warnings)
        lines.append("")

    # Users
    lines.append("USERS")
    lines.extend(_plain_table(
        ["", "New", "Active", "Total"],
        [[w, *_users_cells(u)] for w, u, _ in windows],
    ))
    u = data.users
    if u.new_users:
        names = ", ".join(nu.display_name or nu.email for nu in u.new_users)
        lines.append(f"  New in last 24h: {names}")
    lines.append("")
    if not data.signups.is_empty:
        lines.append("SIGNUP WATCH (last 24h)")
        lines.extend(f"  {line}" for line in _signup_lines(data.signups))
        lines.append("")

    # Flights & Briefings
    lines.append("FLIGHTS & BRIEFINGS")
    lines.extend(_plain_table(
        ["", "New flights", "Briefings", "Manual", "Auto"],
        [[w, *_flights_cells(fb)] for w, _, fb in windows],
    ))
    fb = data.flights_briefings
    lines.append(
        f"  Last 24h -- single-briefing: {fb.flights_single_briefing}, "
        f"refreshed: {fb.flights_refreshed}, GRAMET: {fb.gramet_count}, "
        f"LLM digest: {fb.digest_count}"
    )
    lines.append("")

    # Donations
    don = data.donations
    lines.append("DONATIONS")
    if don.count > 0:
        lines.append(f"  Count: {don.count}   Total: ${don.total_usd:.2f}")
        for d_ in don.donations:
            kind = "recurring" if d_.recurring else "one-time"
            charged = f"{d_.amount:.2f} {d_.currency}"
            lines.append(
                f"  - {d_.donor or 'anonymous'}: {charged} "
                f"(${d_.amount_usd:.2f}, {kind})"
            )
    else:
        lines.append("  No donations in this period.")
    lines.append("")

    # Edge bans
    eb = data.edge_bans
    lines.append("EDGE BANS (LAST 24H)")
    if eb.bans:
        lines.append(f"  {len(eb.bans)} IP(s) banned at the edge for scanning (routine):")
        for b in eb.bans:
            lines.append(
                f"  - {b.ip}{' (repeat)' if b.repeat else ''}: "
                f"{b.hours} h from {b.first_banned_at.strftime('%m-%d %H:%M')} UTC, "
                f"{b.errors}/{b.requests} errors — {_sites_text(b.sites)}"
            )
    elif eb.available:
        lines.append("  No IPs banned.")
    else:
        lines.append("  Ban log not available.")
    lines.append("")

    # Debriefs
    db_ = data.debriefs
    lines.append("FLIGHT DEBRIEFS")
    if db_.total_count > 0:
        summary = (
            f"flown: {db_.flown_count}, cancelled: {db_.cancelled_count}"
        )
        if db_.monitoring_count:
            summary += f", monitoring: {db_.monitoring_count}"
        lines.append(f"  Debriefed: {db_.total_count}  ({summary})")
        for r_ in db_.recent:
            line = f"  - {r_.route_name} [{r_.decision}]"
            if r_.summary:
                line += f" — {r_.summary}"
            lines.append(line)
            if r_.note:
                lines.append(f"      note: {r_.note}")
    else:
        lines.append("  No debriefs in this period.")
    if db_.ratings:
        lines.append("  Thumbs: " + _ratings_text(db_.ratings, "up", "down", ", "))
    lines.append("")

    # Performance
    perf = data.performance
    lines.append("PERFORMANCE & RESOURCES")
    lines.append(f"  Total cost:      ${perf.total_cost_usd:.4f}")
    lines.append(f"  LLM tokens:      {_fmt_tokens(perf.total_llm_input_tokens)} in / {_fmt_tokens(perf.total_llm_output_tokens)} out")
    lines.append(f"  Disk usage:      {_fmt_bytes(perf.total_disk_bytes)}")
    if perf.avg_elapsed_seconds is not None:
        lines.append(f"  Avg briefing:    {perf.avg_elapsed_seconds:.1f}s")
    if perf.avg_queue_wait_seconds is not None:
        lines.append(f"  Avg queue wait:  {perf.avg_queue_wait_seconds:.1f}s")
    if perf.briefing_count_for_perf > 0:
        lines.append(f"  Sample size:     {perf.briefing_count_for_perf}")
    lines.append("")

    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Send
# ---------------------------------------------------------------------------


#: New accounts, created or refused, from one IP in 24h that are worth a look.
SIGNUPS_PER_IP_WARN_MIN = 3


def _warnings(data: AdminDigestData) -> list[str]:
    """What the admin should look at today: the reason for the ⚠️ in the subject.

    Bans are not one: autoban blocking scanners is routine. These are the signs
    that someone got further, or that nobody is watching.
    """
    out = [a.summary for a in data.edge_alerts.alerts]
    if not data.edge_alerts.available:
        out.append("The attack checks on the server are not running")
    # Both files come from autoban: when the checks are down, one line is enough.
    if data.edge_alerts.available and not data.edge_bans.available:
        out.append("The ban log is not available")
    out += [
        f"{n} new accounts tried from {g.key}"
        for g in data.signups.by_ip
        if (n := len(g.created) + len(g.refused)) >= SIGNUPS_PER_IP_WARN_MIN
    ]
    return out


def _subject(data: AdminDigestData) -> str:
    """Subject line; the app's donation heart flags a period with a donation,
    a warning sign a day with something to check (``_warnings``)."""
    label = data.period_label or "Daily"
    heart = " 💙" if data.donations.count > 0 else ""
    warn = " ⚠️" if _warnings(data) else ""
    return f"[FlyFun] Admin Digest{warn}{heart} — {label}"


def send_admin_digest(
    recipients: list[str],
    data: AdminDigestData,
    *,
    smtp_config: SmtpConfig | None = None,
) -> None:
    """Build and send the unified admin digest email."""
    if not recipients:
        logger.debug("No recipients for admin digest, skipping")
        return

    msg = MIMEMultipart("alternative")
    msg["Subject"] = _subject(data)
    msg["From"] = (
        smtp_config.from_address
        if smtp_config
        else "FlyFun Weather <noreply@flyfun.aero>"
    )
    msg["To"] = ", ".join(recipients)

    msg.attach(MIMEText(_build_plain(data), "plain", "utf-8"))
    msg.attach(MIMEText(_build_html(data), "html", "utf-8"))

    send_message(msg, smtp_config)
    logger.info("Admin digest sent to %d recipient(s)", len(recipients))
