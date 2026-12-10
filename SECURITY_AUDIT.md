# Security Audit — Flyfun Weather (fixed findings)

Flyfun Weather (backend, the shared `flyfun-common` auth library, web frontend, iOS app and deployment) has been reviewed in a series of security passes since the initial audit on 2026-02-26, with updates on 2026-03-23, 2026-04-20, 2026-05-20, 2026-06-11, 2026-06-20, 2026-06-28, 2026-10-02 and 2026-12-10. This file lists the findings from those passes that have been fixed. Open findings are tracked privately and are added here once they are fixed and deployed.

To report a vulnerability, see [`SECURITY.md`](SECURITY.md).

---

## 2026-12-10 pass

| ID | Severity | Finding | Fixed |
|----|----------|---------|-------|
| 2026-12-H1 | High | Flight altitude fields were unbounded, so a single request could make the altitude-table sweep and the advisory engine do unbounded work and hold server resources. | weather `661b2e9d` (2026-12-10) |
| 2026-12-H2 | High | The flight duration field accepted any number, including NaN; an out-of-range value stored on one flight could stop the live-observation tick for all users. | weather `661b2e9d` (2026-12-10) |
| 2026-12-M5 | Medium | MCP tool arguments used as flight IDs and pack timestamps were placed into API paths without validation or encoding. | weather `661b2e9d` (2026-12-10) |
| 2026-12-M6 | Medium | Flight replay and recap endpoints did not apply the owner's position-sharing setting for other viewers. | weather `661b2e9d` (2026-12-10) |
| 2026-12-M7 | Medium | The digest locale preference was free text and was used to build a file path for the prompt. | weather `661b2e9d` (2026-12-10) |
| 2026-12-M22 | Medium | The route-distance endpoint accepted an unbounded number of waypoints. | weather `661b2e9d` (2026-12-10) |
| 2026-10-L14 (part) | Low | The feedback-triage classification was stored without checking it against the allowed values and shown unescaped in the admin view. | weather `661b2e9d` (2026-12-10) |

## 2026-10-02 pass

| ID | Severity | Finding | Fixed |
|----|----------|---------|-------|
| 2026-10-C1 | Critical | Magic-link email lookup used a pattern match, so special characters in a requester's address could resolve to a different user's account. | `flyfun-common` 0.6.8 |
| 2026-10-C1b | Critical | Account email matching under an accent-insensitive database collation could resolve a look-alike internationalised address to an existing account. | `flyfun-common` 0.6.8 |
| 2026-10-C2 | Critical | OAuth redirect pages embedded a client-registered redirect URI in an inline script without escaping, allowing script injection on the app's origin. | `flyfun-common` 0.6.8 |
| 2026-10-H3 | High | The magic-link email validator used a regular expression with quadratic running time and no length limit, so a single unauthenticated request with a very long address could stall the API worker. | `flyfun-common` 0.6.16 (2026-12-09) |
| 2026-10-M1 | Medium | The feedback `flight_id` field was not validated and could inject text into the trusted section of the feedback-triage prompt. | 2026-10-02 |
| 2026-10-M5 | Medium | The local HTTPS development server, which runs with authentication disabled, listened on all network interfaces. | 2026-10-02 |
| 2026-10-L1 | Low | The pack refresh-status endpoint did not check flight visibility, and a non-owner's poll could suppress the owner's completion notification. | 2026-10-02 |

## 2026-06-28 pass (iOS client)

| ID | Severity | Finding | Fixed |
|----|----------|---------|-------|
| 2026-06-28-iOS-1 | Medium | On-device briefing caches and the offline PIREP queue were written without file protection, and the regenerable cache was included in backups. | weather `cdb5a469` |
| 2026-06-28-iOS-2 | Low/Medium | The keychain bearer token was not bound to the device and could be restored onto another device from a backup. | `rzutils` 1.0.31, `flyfun-common` `61447af`, weather `e8a072c6` |

## 2026-06-20 pass

| ID | Severity | Finding | Fixed |
|----|----------|---------|-------|
| 2026-06-20-H1 | High | OAuth dynamic client registration had no rate limit. | `flyfun-common` 0.6.0 |
| 2026-06-20-H2 | High | The OAuth consent form was not bound to the specific authorization request, so a forged submission could approve a different client or scope. | `flyfun-common` 0.6.0 |
| 2026-06-20-H3 | High | OAuth refresh tokens never expired. | `flyfun-common` 0.6.0 (90-day sliding expiry) |
| 2026-06-20-M1 | Medium | A viewer of a shared flight could recalculate advisories and overwrite the owner's stored results. | weather `3ca80823` |
| 2026-06-20-M4 | Medium | The privacy documentation described feedback contact consent as opt-in while the code treated it as opt-out. | Docs (`GDPR.md`), 2026-06-20 |
| 2026-06-20-M5 | Medium | The request-validation error handler logged submitted field values, including personal flight data. | weather `3ca80823` |
| 2026-06-20-M6 | Medium | Raw TypeScript sources and source maps were served publicly. | 2026-06-20 (blocked at the edge) |

## 2026-06-11 pass

| ID | Severity | Finding | Fixed |
|----|----------|---------|-------|
| 2026-06-H1 | High | Stored XSS: a flight-profile name was rendered unescaped in the digest profile-mismatch banner, including on shared briefings. | 2026-06-11 |
| 2026-06-M1 | Medium | Open redirect: the magic-link verify page could navigate to an absolute URL taken from the query string. | 2026-06-11 |
| 2026-06-M3 | Medium | The request-validation error handler logged raw request bodies, which could include plaintext Autorouter credentials. | 2026-06-11 |
| 2026-06-M4 | Medium | The MCP server's token verifier accepted any non-empty bearer token instead of validating it. | 2026-06-11 |
| 2026-06-L1 | Low | Flight create and update accepted aircraft and profile IDs without checking that the caller owned them. | 2026-06-11 |
| 2026-06-L2 | Low | The pack-integrity HMAC key could be derived from an empty value when the signing secret was unset. | 2026-06-11 |
| 2026-06-L4 | Low | Development-mode Autorouter credentials were stored at a fixed, world-readable temporary path. | 2026-06-11 |
| 2026-06-L5 | Low | The sample environment file enabled LLM tracing by default. | 2026-06-11 |
| 2026-06-I1 | Info | Client sources and source maps were served publicly (fixed with 2026-06-20-M6). | 2026-06-20 |
| 2026-06-I2 | Info | The app server did not honour proxy headers, so it saw the proxy's address and scheme instead of the client's. | 2026-06-11 |

## 2026-05-20 pass

| ID | Severity | Finding | Fixed |
|----|----------|---------|-------|
| 2026-H1 | High | The magic-link 6-digit sign-in code had no per-code attempt limit, so it could be brute-forced. | `flyfun-common` 0.4.1 (2026-05-20) |
| 2026-M2 | Medium | The magic-link per-IP limiter read a client-supplied forwarding header instead of the address set by the proxy. | `flyfun-common` 0.4.1 (2026-05-20) |
| 2026-M3 | Medium/Low | PIREP queries by flight or pack were not scoped to the caller, linking community reports to other users' private flights. | 2026-05-20 |

## 2026-04-20 pass

| ID | Severity | Finding | Fixed |
|----|----------|---------|-------|
| H1 | High | Docker container ports were bound to all host interfaces, bypassing the TLS reverse proxy and its security headers. | 2026-04-21 |
| M-new-4 | Medium | Admin identity was matched by email without case normalisation, and unverified provider emails were accepted. | 2026-05-20 (weather + `flyfun-common` 0.4.2) |
| M-new-9 | Medium | The active-refreshes endpoint returned every user's refresh activity to any signed-in user. | 2026-10-02 |
| L-new-8 | Low | Email addresses were written in full to operational logs. | 2026-06-20 |

## 2026-02-26 / 2026-03-23 passes

Recorded as fixed and re-confirmed in the 2026-04-20 pass.

| ID | Severity | Finding | Fixed |
|----|----------|---------|-------|
| H1 (old) | High | Skew-T and hodograph endpoints were open to path injection through unvalidated parameters. | Before 2026-04-20 |
| H2 (old) | High | Shareable briefings exposed flights the viewer was not allowed to see (IDOR). | Before 2026-04-20 |
| M2 (old) | Medium | Server-sent-event streams leaked database sessions. | Before 2026-04-20 |
| M4 (old) | Medium | CPU-heavy PDF and plot endpoints had no rate limit. | Before 2026-04-20 |
| L1–L6 (old) | Low | Six hardening items from the first passes, including startup secret validation, input length validation and filename handling. | Before 2026-04-20 |

---

## Positive controls

Re-confirmed from scratch in the 2026-10-02 pass: ORM-only data access with no user-reachable raw SQL; no `shell=True`, `eval`/`exec`, pickle or unsafe YAML; no SSRF (all outbound hosts are constant); path sanitisation plus allowlists on every file-serving path; admin gating complete across all admin routers; owner checks return 404 consistently and no client-settable privilege fields; the web frontend escapes every user-controlled field and keeps no tokens in web storage; security headers at the edge, loopback-bound ports, non-root container, API docs disabled in production, and production refuses a missing or development signing secret; Stripe webhook signature and idempotency checks; account deletion is fail-closed; on iOS, the keychain token is device-bound, there are no ATS exceptions or web views, and debug bypasses are compiled out of release builds.
