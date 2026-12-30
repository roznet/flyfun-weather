# Multi-User Deployment

> Deploy WeatherBrief as a shared service for invited pilots at weather.flyfun.aero

## Intent

Make WeatherBrief available to a small group of trusted pilots (friends, not public). Each user manages their own flights and briefings, enters their own autorouter credentials, and has individual preferences. Usage is tracked per-user for cost awareness and rate limiting.

## Infrastructure

### Existing setup (DigitalOcean droplet — connect.flyfun.aero)

- **Caddy** reverse proxy with auto-TLS (sites-enabled pattern), in Docker with host networking
- **Shared MySQL 8.0** on `shared-services` Docker network
- **Docker Compose** per-app, all joining `shared-services` network
- **DNS** managed via DigitalOcean, Caddy auto-obtains Let's Encrypt certs

### Target architecture

```
weather.flyfun.aero (Caddy) → localhost:8020 → weatherbrief      (FastAPI + uvicorn)
mcp.flyfun.aero     (Caddy) → localhost:8021 → weatherbrief-mcp  (same image, MCP server)
    both → shared-mysql (Docker network: shared-services)
         → /app/data (artifacts) + /data/ecmwf (GRIB) + /app/snapshot_inbox, /app/hewson_inbox (ro, compute-node artifacts)
```

Port 8020 chosen to avoid conflicts with existing services (8000=maps, 8010=boarding). Both
services build from the same image; only the app reads `.env`/`.env.secrets`. `mcp-server` gets
its four variables from `environment:` in the compose file (no `env_file`, so no secrets) and starts only once the app's healthcheck
passes. The app container has a **5G memory limit** (raised 3G→4G→6G for GRIB-decode headroom, trimmed to 5G to stop host swapping — the
rationale is in `docker-compose.yml` comments, don't lower it) and logs to **journald** so logs
survive a `--build` rebuild.

### Content Security Policy

Caddy injects CSP headers via `deploy/weather.flyfun.aero.caddy`. Key directives:

| Directive | Value | Why |
|-----------|-------|-----|
| `script-src` | `'self' 'unsafe-inline'` | Bundled JS + inline theme/login scripts |
| `style-src` | `'self' 'unsafe-inline'` | Local CSS + inline styles in admin/costs pages |
| `img-src` | `'self' data: blob: *.tile.openstreetmap.org tiles.stadiamaps.com` | Leaflet map tiles (light/dark themes) |
| `connect-src` | `'self' *.flyfun.aero` | API calls + cross-subdomain (forms.flyfun.aero) |
| `form-action` | `'self' accounts.google.com` | Google OAuth redirect |
| `frame-ancestors` | `'self' talks.flyfun.aero` | Only the talks site (private `flyfun-talks` repo) may frame app pages — its live slides iframe briefings and `/embed.html`; same-site, so the `.flyfun.aero` Lax auth cookie still rides along. Replaces `X-Frame-Options`, which would contradict it (also sets `font-src 'self'`, `base-uri 'self'`) |

**Gotcha**: Any new external resource (CDN script, external fetch, new tile provider) will be silently blocked. The `/code-review` command checks PRs against this policy. When adding external resources, either update the CSP in the Caddy file or refactor to stay within the policy.

The same Caddy file also owns three things the app never sees: it **answers** `/.well-known/apple-app-site-association` (Universal Links, appID `M7QSSF3624.net.ro-z.flyfun-weather`) and `/.well-known/oauth-authorization-server` (RFC 8414 metadata — advertises only the `flights:read` scope; the broad `mcp` scope is advertised from mcp.flyfun.aero's own site file) from literal `respond` blocks, and it **404s** `/ts/*` and `*.map` so the StaticFiles mount can't leak TypeScript sources or sourcemaps. Change any of those and the edit belongs in the Caddy file, not in Python.

## Development Mode

`ENVIRONMENT=development` (from `.env`) activates dev mode. File storage and API routes are identical to prod; first startup creates DB, tables and the dev user automatically, so there is no manual setup.

| Concern | Development | Production |
|---------|------------|------------|
| Auth | Auto-injected dev user (`dev-user-001` / `dev@localhost`) + `/auth/dev-token` | Google / Apple OAuth or magic link → JWT |
| Database | `sqlite:///{DATA_DIR}/flyfun.db` (shared with the other flyfun apps via the common engine) | MySQL (shared-services) |
| Artifacts | `data/packs/...` | `/app/data/packs/...` (volume) |
| TLS | None (localhost) | Caddy auto-TLS |
| Rate limits | Bypassed (dev counts as "privileged", same as admin) | Enforced per-user |
| Credential encryption | Same (Fernet) | Same (Fernet) |

## Database Schema (MySQL / SQLite via SQLAlchemy)

Column definitions live in code — shared rows (`users`, `user_preferences`, `cost_ledger`, `api_tokens`) in **flyfun-common**, app-specific rows in `db/models.py`. This section records identity/keys, ownership, and the non-obvious design rules, not the column lists (read the models for those).

**Shared rows (flyfun-common):**
- **users** — `id` UUID PK; `provider` (`google`/`apple`/`api` for bot/agent) + `provider_sub` UNIQUE OAuth subject; `approved` (auto-approved on signup, admin-revocable); `spending_limit` FLOAT (renamed from `credit_balance`).
- **user_preferences** — `user_id` PK/FK; `app_prefs_json` (defaults, service toggles, advisory prefs, digest config — renamed from `defaults_json`, digest merged in); `encrypted_creds_json` (Fernet-encrypted autorouter creds — renamed from `encrypted_autorouter_creds`); `setup_completed`.
- **cost_ledger** — append-only USD cost tracking (replaced the old credit_ledger). See [cost-attribution-design.md](./cost-attribution-design.md).
- **api_tokens** — `token_hash` = SHA-256 of an `ff_…` token (legacy `wb_` still accepted); `revoked` is a soft-delete kept for the audit trail.

**App-specific rows (`db/models.py`):**

### flight_profiles & user_aircraft
**The rule (#777): aircraft = what the machine is and can do (identity, cruise speed, service ceiling); profile = what I intend to do with it (cruise altitude, ceiling, flight rules, models, advisories) plus judgment.** `flight_profiles` holds the mission in `settings_json` (`system_template_key` → `configs/system_profiles.json`); `user_aircraft` holds the machine (cruise speed, `ceiling_ft` = *service* ceiling, FIKI, IFR). They are **independent**: picking an aircraft never changes the flight's altitude or ceiling, and the two ceilings stay separate on purpose — prod had 74 users flying one aircraft under profiles with different ceilings (mostly template values), so moving the ceiling to the aircraft would have changed their results. Clients only *warn* when the flight ceiling exceeds the aircraft's service ceiling; they never clamp (the pilot may want the analysis above it).

- **Speed lives only on the aircraft.** Profiles carry no `speed_kt` (stripped by migration 103, which first copied it onto speedless aircraft so flights kept their cruise IAS). `atmo.resolve_cruise_speed_ias` / `resolveCruiseSpeedIAS` take the aircraft speed alone; `packs._resolve_cruise_ias_kt` resolves the flight's aircraft via `storage.aircraft.resolve_flight_aircraft`.
- **Every user always has exactly one default aircraft.** `storage.aircraft.ensure_default_aircraft` (mirrors `ensure_default_profile`) runs on `GET /aircraft` and `create_flight`: it promotes the oldest aircraft when none is default, or synthesises a **placeholder** ("My aircraft", `ZZZZ`, speed from the default profile, `is_placeholder=true`). `create_flight` attaches `req.aircraft_id or` the default, which covers MCP and the ChatGPT agent (neither sends one). `flights.aircraft_id` stays nullable (`SET NULL`): a NULL (pre-#777 rows, the legacy `aircraft_id = 0` clear sentinel on PATCH) resolves to the owner's default **on read**, never written back (a PATCH that re-sends that resolved default id leaves the NULL alone) — the same way a NULL `profile_id` reads the default profile. `get_default_aircraft` memoises per session (`session.info`) so the flight list resolves it once per owner.
- **Placeholder lifecycle.** The marker is the `is_placeholder` column, *not* `icao_type == 'ZZZZ'` (a pilot whose type isn't in the catalogue may keep ZZZZ). Any `PUT` clears it. A `POST` while the placeholder is the user's **only** aircraft replaces it server-side (new one default, flights + PIREPs re-pointed, placeholder deleted), so web, iOS and the onboarding wizard need no client logic; alongside other real aircraft it is an ordinary aircraft.
- **FIKI on create (#850).** A `POST` that omits `is_fiki` takes the default profile's answer (`storage.aircraft.default_profile_declares_fiki`: the `ifr_fiki` template, or the retired FIKI Icing card on); an explicit `false` stays false. The web welcome wizard asks directly ("FIKI equipped", pre-ticked from the chosen profile): before it did, 12 of 14 IFR FIKI sign-ups after #777 got a non-FIKI aircraft and their icing graded non-FIKI.
- **Delete guard.** Deleting the last aircraft is a 409; deleting the default promotes the oldest remaining one. `PUT is_default=false` on the default is ignored (there is always one default; make another default instead). ICAO type data is a static JSON file (`configs/icao_aircraft_types.json`, ~150 GA types loaded into memory), not a table — searched via `storage/aircraft_types.py`. **Privacy rule:** `tail_number`/`nickname` are returned only when `viewer_id == aircraft.user_id`; type/capabilities are always visible. This applies uniformly across flight-detail, shared flights, and PIREPs.

### flights
PK `id = {route_slug}-{target_date}-{hash}` — same route+date with different time/altitude is a different flight. `departure_time` is aware-UTC (replaced the old `target_date` + `target_time_utc`); `alt_departure_time` drives "what-if" alt-time advisories. Notable flags: `private` (hide from others' shared links), `auto_refresh`/`auto_refresh_hour`/`last_auto_refresh_at`, `flexibility` (`none|alternate|same_day|prev_day|next_day` — timing-scenario mode), `notify_override` (`default|notify|mute`, per-flight notification override, independent of `auto_refresh`), `verification_status`, `raw_route` + `parser_version` (the Field-15 route the pilot typed), `share_code` (random base62 token for `/s/{code}`). `retention_pinned` (migration 101) exempts every pack of the flight from all retention tiers, kept until unpinned (deliberately unbounded: pins are few and hand-set) — for flights a talk or write-up links to; set with `scripts/ops/pin_flight.py` (prod over ssh, `--local` for dev). Pin **before** T1 (30 days after departure): a pin keeps what is still on disk and cannot restore packs T1 already stripped — the script warns when it finds some. FKs to `flight_profiles`/`user_aircraft` are SET NULL on delete; `user_id` cascades.

### flight_subscriptions
Read-only sharing between pilots — surfaces the owner's latest briefing on the subscriber's flight list and flight/briefing pages; write endpoints still gate on `row.user_id == viewer_id`. UNIQUE `(flight_id, user_id)` prevents double-subscription, and `subscribe_flight` catches the resulting `IntegrityError` inside a SAVEPOINT to make concurrent POSTs idempotent. The privacy flip is enforced at query time in `list_flights_with_role`: subscribed flights disappear from the recipient's list when `flights.private = TRUE`.

### briefing_packs
Pack metadata only — the artifacts themselves are files (see [data-models.md](./data-models.md)). Notable columns: `assessment` GREEN/AMBER/RED + reason, `integrity_hmac` (tamper check over pack contents), `flight_params_hash` (stamped flight params; the refresh gate forces a full refresh when it no longer matches — NULL on pre-088 packs means "leave alone"), `model_init_times_json`, `artifact_path`. JSON/flag columns omitted for brevity: `grib_init_times_json`, `model_sources_json`, `models_skipped_region_json`, `diagnostics_json`, the alt-time fields (`alt_assessment*`, `has_alt_advisories`), and the DWD / Met Office surface-chart reference columns (`{dwd,metoffice}_charts_run_cycle`/`_default_id`/`_in_coverage`/`_within_horizon`). Chart bytes live in the shared `DATA_DIR` cache; the row stores only references.

### briefing_usage & feedback
`briefing_usage` — per-refresh resource accounting (Open-Meteo call count, GRAMET success/fail, LLM model + input/output tokens, result size, elapsed + queue-wait seconds, `triggered_by` = user/scheduler/admin) that feeds cost attribution. `feedback` — user submission with `category`, workflow `status` (`pending → ready → replied`/`ignored`), and AI triage (`classification` = BUG_FIXABLE/RESPOND_ONLY/NEEDS_INVESTIGATION/DEFER_TO_HUMAN, `confidence`, `ai_analysis`, plus audit `triage_prompt`/`triage_raw_response` stored as MEDIUMTEXT on MySQL), `admin_reply`/`admin_notes`.

### pireps
Pilot weather reports (community observations) — full schema in `designs/future/pirep-plan.md`. `client_uuid` UNIQUE for offline dedup; `source` = manual/inflight/postflight; `aircraft_id`/`pack_id`/`user_id` are all SET NULL on delete (`user_id` nulled to anonymize on account deletion). **Permission gating:** `pirep_can_view`/`pirep_can_publish` flags in `app_prefs_json` (admin sets per-user or bulk); feature-gating 403s must NOT trigger a login redirect in the frontend (see `apiFetch` in `web/ts/utils.ts`). **Flight query:** matched by `pack_id`, or for pack-less PIREPs by user + flight time window (departure ±2h). **Retention:** never deleted, and packs linked to PIREPs are exempt from T1/T2 retention cleanup.

### device_tokens & flight_briefing_seen
`device_tokens` — APNs push tokens, **live** (`notify/push.py`, `api/devices.py`): `user_id` FK CASCADE, `token` UNIQUE, `environment` sandbox/production **as reported by the client** (never inferred from the server env — routing is per-token). Rows APNs reports dead (`Unregistered`/`BadDeviceToken`) are deleted on send. `flight_briefing_seen` — per-(user, flight) server-derived badge state; both are covered in [ios-app-briefing-notifications.md](./ios-app-briefing-notifications.md).

Other app tables not owned by this doc (`flight_debriefs`, `system_messages`, `cost_config`, the `verification_*` family) are listed in [architecture.md](./architecture.md).

## Authentication (via flyfun-common)

Auth, JWT, encryption, DB engine, and user models are provided by `flyfun-common` (shared across flyfun apps). WeatherBrief mounts the common auth router and extends it with a custom `/auth/me` endpoint (registered first for priority).

### OAuth flow

Google Sign-In and Sign in with Apple via `authlib`. JWT (HS256, 7-day expiry) in httpOnly secure cookie (`flyfun_auth`, cross-subdomain on `.flyfun.aero`).

1. User clicks "Sign in with Google/Apple" → consent screen
2. Callback exchanges code for ID token → lookup/create user (auto-approved)
3. `on_new_user` callback creates `UserPreferencesRow` + sends welcome/admin emails
4. Issue JWT cookie; all `/api/*` routes validate via `current_user_id()` dependency from flyfun-common

**A handler that uses the database is a plain `def`.** FastAPI runs it in a thread; in an `async def` its queries would run on the event loop of the single worker. A handler that has to `await` (the Stripe webhook) does its database part in `run_in_threadpool`. `tests/test_db_scope.py` lists the exceptions (flyfun-common's `find_event_loop_db`).

**Every `get_db` is `Depends(get_db, scope="function")` (#784).** The default "request" scope commits only *after the response has been sent*: MCP `create_flight` answered 201, and its immediate refresh call 14 ms later 404'd. A failed commit also returned 200. With "function" scope the commit runs after the handler and its serialization, before the first byte; a failed commit is a 500. flyfun-common's `current_user_id` uses the same scope, and a bare `Depends(get_db)` next to it would open a second session. On SQLite that second session locks against the token's `last_used_at` write. `tests/test_db_scope.py` asserts that no route resolves `get_db` at request scope (flyfun-common's `find_request_scoped_db`). Session work after the handler returns (a `StreamingResponse` body) owns a `SessionLocal()`.

**No `Depends(get_db)`-backed auth on endpoints that wait (#719).** `current_user_id()` takes `Depends(get_db, scope="function")`, so its session stays checked out until the handler returns, not just for the user lookup. Before #784 it was held until the response had been sent, a file transfer included. The engine keeps SQLAlchemy's default pool (5 + 10 overflow, 30 s `pool_timeout`) and sync endpoints run up to 40 at a time in Starlette's threadpool, so ~15 requests waiting on something slow starve every other checkout and the whole app 500s (2026-10-09: one map pan over observed tiles, 3 min of `QueuePool limit` errors). Rule:
- An endpoint that waits on upstream HTTP, a render, or a large file transfer, and does no other DB work, authenticates with `weatherbrief.api.deps.current_user_id_short`: it calls `current_user_id(request, db)` on a session it owns, commits (an API token's `last_used_at`) and closes it before the handler runs. Same checks, same 401/403s. Used by all 7 `/api/observed/*` endpoints and `/api/nav/airports-db` (8 in total).
- An endpoint that also takes `Depends(get_db, scope="function")` keeps `current_user_id`: it shares the request-cached session, so the short variant would only add a second checkout. If such an endpoint waits on something slow, own a short `SessionLocal()` for its DB work instead (`/airport-profile`, `/refresh/stream`).
- Tests override `current_user_id_short` on those endpoints; overriding `current_user_id` has no effect there (it is called, not resolved through `Depends`). `tests/test_short_auth.py` pins both the fix and the premise (a control test shows `current_user_id` *does* hold a connection on this FastAPI version).
- Not converted, judged fast enough: chart proxies (served from the local disk cache), hewson-map slices (local npz), skew-T/GRAMET renders (do DB ownership checks via `get_db`).

Admin identity: `ADMIN_EMAILS` env var (comma-separated). Dev user is always admin. Custom `/auth/me` adds `is_admin` and `setup_completed` fields.

### Signed-in session only

Some routes accept the web cookie or the apps' Bearer session JWT, never an `ff_` API token (manual, agent or a connected app's OAuth token, whatever its scope): flyfun-common's `require_first_party_session` (403 for a token). Weather uses it for:
- **Admin**: `api/admin.py:admin_user_id(request, db)` is the plain check (session, then `ADMIN_EMAILS`); `require_admin` is its thin `Depends` wrapper for routes, and `is_admin_request(request, db)` its boolean form for the direct callers (force refresh and the rate-limit bypass in `packs._can_force_refresh`, past-dated flights in `flights._is_admin_or_dev`, Met Office charts in `_chart_serving`). So an admin's own token, or their Claude connector, gets ordinary-user treatment. Every `/api/admin/*` route resolves `require_admin` except the signed one-click approval link and the node usage upload (`usage:ingest` service token); `tests/test_session_only_routes.py` checks this over the route table.
- **API tokens**: `POST /api/tokens` and `DELETE /api/tokens/{id}` (listing accepts any credential).
- **Account**: `GET /api/account/export`, `DELETE /api/user/preferences/autorouter`; flyfun-common applies it to account deletion, `/auth/logout-all`, the OAuth consent screen and Autorouter link/unlink.

The iOS and Android apps authenticate with a session JWT, so these routes work from them; the MCP server only calls flight, briefing and map routes.

### Cross-origin check

`OriginCheckMiddleware` (flyfun-common) refuses (403, logged as `Refused cross-origin ...`) a cookie-authenticated POST/PUT/PATCH/DELETE whose `Origin` (or `Referer`) is neither the request's host nor `PUBLIC_BASE_URL`/`ALLOWED_ORIGINS`. Requests without the cookie (iOS, Android, MCP, webhooks) are never checked; `/auth/callback/*` (Apple's form_post) is exempt. A sibling site that must post with the cookie needs its origin in `ALLOWED_ORIGINS`.

### Magic-link (email) flow

A third sign-in path alongside Google/Apple, for users who don't want to link their flying activity to either SSO. Mints the *same* `flyfun_auth` JWT — the only difference is identification. Implementation lives in `flyfun_common.auth.magic_link`; weather wires the email callback at `api/app.py:create_app`.

1. `POST /auth/magic-link/request` `{email}` — issues a 256-bit token (`secrets.token_urlsafe(32)`) and a 6-digit OTP, stores SHA-256 hashes only in `magic_link_tokens`, invokes `weatherbrief.notify.magic_link_email.send_magic_link_email`. Always returns 200 (no account enumeration).
2. `GET /auth/verify?token=...` — **does not consume the token**; 302s to `/auth-verify.html?token=...` so email scanners (Outlook ATP, Proofpoint, Mimecast) that pre-click links can't burn single-use tokens.
3. `POST /auth/magic-link/consume` `{token}` — looks up by `lower(email)`, finds-or-creates user (case-insensitive). Existing Google/Apple users with the same email are **re-used as-is** — their `provider` field is preserved. Mints JWT + `flyfun_auth` cookie, 302s.
4. `POST /auth/magic-link/consume-code` `{email, code}` — iOS OTP variant. Same logic, returns `{token, user_id}` JSON (no cookie). Lets the iOS app accept a 6-digit code typed in by a user reading the email on their laptop.

### App tickets (flyfun-common 0.6.22)

Boarding signs FlyFun users in without `JWT_SECRET` or database access: rules and contract in flyfun-common's `designs/app-ticket.md`. Weather is the one server that answers for it, and owns only:

- **Table** `app_user_handles` (migration 130). Run the migration **before** setting `APP_TICKET_AUDIENCES=boarding`. Never purge its rows as orphans: a row without its user is how boarding learns that the account was deleted.
- **Merging accounts**: `scripts/ops/merge_users.py` moves the rows, so that the absorbed account doesn't read as deleted. A merge by hand must do the same, in the same transaction.
- **Never** list boarding's bundle id in `APPLE_APP_IDS`.

### Signup limits (#1065)

New accounts (never sign-ins to an existing one) go through `flyfun_common.auth.signup_guard`: 2 email signups per IP per 24 h, 5 Google/Apple per IP per 24 h, 2 per 24 h and 5 per 7 days on an email domain that is neither mainstream nor allowlisted, and disposable domains refused. Rules, numbers and rationale live in flyfun-common's `designs/auth.md`; weather owns only:

- **Table** `signup_events` (migration 126), purged after 90 days by the scheduler's retention loop next to the magic-link purge.
- **Admin alert**: `_on_signup_refused` in `api/app.py` → `notify/admin_email.send_signup_refused_alert` (flyfun-common de-dups to one per IP / domain per 24 h).
- **Digest**: "Signup watch (last 24h)" in the admin digest (`_get_signups_section`), shown only when something happened: IPs with 2+ attempts, non-standard domains, refused count, scripted-looking new users. If `signup_events` can't be read (missing table), it shows "Signup log not available" instead of disappearing, so an outage never reads as "no signups".
- **Allowlist** for a club or company domain: `FLYFUN_SIGNUP_ALLOWED_DOMAINS` (comma list) or `FLYFUN_SIGNUP_ALLOWED_DOMAINS_FILE`, read per signup, no restart.
- `web/auth-verify.html` shows the server's 429/400 message to the pilot instead of "link expired". The apps still show their generic sign-in error.
- The scanner that prompted this came from one IP: the edge (Caddy) IP blocking in the digitalocean repo is the first line; these limits are the app-level second line.

**Token lifecycle.** 15-min expiry, single-use, deleted 24h after expiry by `purge_expired_magic_link_tokens` called from the daily retention loop (`scheduler.py`).

**Rate limits.** DB-backed sliding windows (in `flyfun_common.auth.rate_limit`): 3 requests/hour per email, 10/hour per IP, 5 consume attempts/minute per IP. Bypassed when `is_dev_mode()`.

**Apple Private Relay rejection.** `@privaterelay.appleid.com` addresses can't receive our mail; `/request` returns 400 with a "use Sign in with Apple" message.

**Pending-user parity.** Magic-link consume for an unapproved user returns the same `/login.html?status=pending` redirect as the OAuth callback. The token is *not* marked used so the same link can succeed after admin approval (within 15 min).

**Email content.** `weatherbrief.notify.magic_link_email.send_magic_link_email` sends an HTML + plain-text email containing both the click-through link and the 6-digit code, plus the requesting IP (so the user can spot misuse). Dev mode logs the link/code instead of sending.

**Schema.** `magic_link_tokens` (id, email, token_hash, otp_code_hash, created_at, expires_at, used_at, requested_ip) and `magic_link_consume_attempts` (id, ip, attempted_at). Migration `059_magic_link_tokens.py` creates both tables and adds `ix_users_email` since email-keyed lookup runs on every consume.

### API Token Authentication (bot/agent users)

**Token format**: `ff_` prefix + random characters (legacy `wb_` prefix still accepted). SHA-256 hashed before storage.

**Auth flow**: `Authorization: Bearer ff_...` header → hash lookup → user resolution. Falls through to JWT cookie if no Bearer token.

**User tokens** (`api/tokens.py`, Settings → MCP Access): created through `flyfun_common.tokens.issue_api_token` with a 365-day expiry, at most 5 live tokens (409) and 10 created per 24 h, revoked ones included (429); the web shows both messages as-is. Tokens created before expiry existed keep `expires_at = NULL` (never expire). The list includes connected apps' OAuth tokens (`connected_app: true`, shown with **Disconnect**); deleting one calls `revoke_oauth_grant`, which revokes all of that client's access and refresh tokens for the user, and deleting a manual token calls `revoke_api_token` (which also revokes a paired refresh token). "Log out everywhere" (`/auth/logout-all`, flyfun-common) also disconnects every connected app and revokes the user's `ff_` tokens.

**Admin endpoints**: `POST /api/admin/agents` (create agent + token), `POST /api/admin/agents/{user_id}/tokens` (add token), `DELETE .../tokens/{token_id}` (revoke, via `revoke_api_token`), `DELETE /api/admin/agents/{user_id}` (`revoke_user_credentials`). Agent tokens are service tokens and do not expire. Admin needs a signed-in session (see above): agent tokens themselves can never reach admin routes.

**Consent page**: `create_oauth_router(trusted_redirect_hosts=OAUTH_TRUSTED_REDIRECT_HOSTS)` in `api/app.py` names the known connectors' redirect hosts (Claude, ChatGPT, Google). The consent screen always shows where approving redirects to, and labels a client whose redirect host is not in that list (or a subdomain of one) as unverified. Never add a domain that hosts user content (e.g. bare `googleusercontent.com`).

### Account Deletion

`DELETE /auth/me/account` triggers `_on_delete_user()` callback (in `api/app.py`): cascade-deletes all flights (which cascade-deletes packs), profiles, aircraft, device tokens, usage records, feedback, and removes artifact files from disk. PIREPs are **anonymized** (user_id/aircraft_id set to NULL) rather than deleted — observation data is preserved.

`GET /api/account/export` (in `api/account_export.py`) is the GDPR right-to-portability counterpart: a read-only JSON dump of everything `_on_delete_user` would erase. Keep the two mirrored — when a new user-owned table is added, wire it into both. Secrets/server-internal columns are stripped via a per-table omit-list (e.g. the device-token value). PII must not be logged in the clear: use `mask_email()` from `privacy.py` (GDPR ops-logging rule).

### Admin Hub (Cross-App)

`create_hub_router()` from `flyfun-common` provides cross-app admin endpoints at `/api/admin/hub/*`. Registers "flyfun-weather", "flyfun-maps", "flyfun-forms" with user cost view links. Powers the Systems tab on the admin page.

### Dev mode bypass

`ENVIRONMENT=development` → auth middleware injects dev user, skips JWT.

## Rate Limiting & Usage Tracking

| Resource | Limit | Rationale |
|----------|-------|-----------|
| Open-Meteo calls | 50/day per user | Free tier: 10K/day total |
| GRAMET calls | 20/day per user | Autorouter courtesy |
| LLM digest calls | 20/day per user | Token cost |
| PIREP submit (burst) | 1 per 2 min per user | Prevent spam |
| PIREP submit (daily) | 50/day per user | Reasonable cap; batch sync counts items not calls |

### Per-user limits

Count and quota limits a user can reach, all in `api/limits.py` (env-configurable, read per call; `0` disables one). Admins (`ADMIN_EMAILS`) and dev mode are exempt. A refusal is HTTP 429 with a one-sentence `detail` — the shape the web (`errorToMessage`), iOS (`APIError.serverError(429, detail)`) and Android (`ApiError.ServerError`) clients already show as-is.

| Limit | Env var | Default | Counted from / where enforced |
|---|---|---|---|
| Upcoming flights | `WB_LIMIT_FUTURE_FLIGHTS` | 50 | flights with a future departure; create, and move of a past flight to a future date. Past flights (history) never count |
| Flights created per UTC day | `WB_LIMIT_FLIGHTS_PER_DAY` | 40 | `flights.created_at`; create |
| Auto-refreshed upcoming flights | `WB_LIMIT_AUTO_REFRESH_FLIGHTS` | 15 | own flag or the trip's (same rule as `scheduler._find_due_flights`); flight/trip auto-refresh toggle, adding legs to or creating a flight in an auto-refreshing trip |
| Profiles | `WB_LIMIT_PROFILES` | 30 | all the user's profiles, seeded ones included; create and duplicate |
| Trips | `WB_LIMIT_TRIPS` | 50 | create |
| Push devices | `WB_LIMIT_PUSH_DEVICES` | 10 | not refused: registering past the cap drops the least recently registered devices (`updated_at`), since the apps don't surface a failed registration and the device registering is the one in the pilot's hand |
| Refresh runs per UTC day | `WB_LIMIT_REFRESHES_PER_DAY` | 100 | `briefing_refresh_jobs` rows (written when a run is admitted, before it runs). `skipped` (refresh gate declined, no work) doesn't count; failed/abandoned do. Checked on the manual, streaming, trip-leg and scheduler paths; resumes are not re-checked. Scheduler: the flight stays due and runs after midnight UTC; trip leg: reports `busy` |
| Refresh runs per flight per UTC day | `WB_LIMIT_REFRESHES_PER_FLIGHT_PER_DAY` | 24 | same rows, by flight (any user). Bounds packs added per flight per day without deleting any |
| Trip AI summaries per UTC day | `WB_LIMIT_TRIP_SUMMARIES_PER_DAY` | 20 | `cost_ledger` `trip_summary` rows; returns `unavailable_reason="limit_reached"`, nothing stored, regenerates on the next open after reset |
| Email a briefing to yourself | — | 3 / 10 min, 20 / day | `email_burst_limiter` / `email_daily_limiter` in `api/throttle.py` |
| Flight lookups that miss | — | 60 / hour per user | `flight_lookup_miss_limiter`: 404s from viewer lookups (`_load_flight_or_404` with `viewer_id`), private-not-owned included. Past it, lookups of flights the user doesn't own answer 429 until the window clears; their own flights keep loading |

The in-memory limiters (`SlidingWindowRateLimiter`) are per-process, which is exact for the single uvicorn worker; they reset on restart. Usage counters live in rows owned by the user, so they reset on account deletion.

**Daily LLM budget (service-wide).** `WB_LLM_DAILY_BUDGET_USD` (default 25; `0` disables) caps the day's (UTC) LLM spend across all users: the token part (`token_cost_usd`) of `briefing` ledger rows plus every other non-`topup`/`node` category (trip summary, live highlight, translation, triage), cached 5 min (`api/limits.py:llm_spend_today`; the ledger has no `created_at` index). Once reached, non-admin AI generation is skipped, never a 500: a refresh still produces its briefing with no AI summary (`llm_digest_requested=False`, so the clients offer "Generate"), and `POST …/digest/generate` then answers 429 with `LLM_BUDGET_MESSAGE`; trip summaries return `limit_reached`; live highlights are skipped (glance keeps its headline). One admin email per UTC day per process (`notify/admin_email.py:send_llm_budget_alert`). Observed spend at the time of writing was a few dollars a day, so the default leaves roughly an order of magnitude of headroom.

Every refresh logged to `briefing_usage` with timing metrics (`elapsed_seconds`, `queue_wait_seconds`, `triggered_by`). Freshness check via `check_freshness()` in `fetch/model_status.py`.

### Refresh Queue & Concurrency

| Resource | Limit | Notes |
|----------|-------|-------|
| Refresh queue depth (server) | 5 | `MAX_QUEUE_DEPTH`; returns 503 when full; scheduler bypasses queue limit |
| Concurrent refreshes (per user) | 1 running, 3 admitted | `MAX_PER_USER` caps what one user has *running*: below the executor's 2 workers, so one user can never hold every worker. The two user refresh endpoints (queued and stream) admit up to `MAX_PER_USER_ADMITTED` = 3 per user (#1103): a second or third refresh is held in the owner's lane (`try_register(wait_behind_own=True)` + `start_or_hold`) and handed to the executor when the running one ends, oldest first. Held refreshes don't count toward `MAX_QUEUE_DEPTH`, so they never take queue room from anyone else. Past 3: 429, logged as `LIMIT_HIT limit=refresh_in_progress` on both endpoints. Trip legs, scheduler and resume runs don't wait: a trip leg is still refused (`busy`) while its owner has one running or held |
| Heavy generation (PDF + Skew-T) | 3 concurrent | Single combined `threading.Semaphore(3)` in `api/throttle.py`; returns 503 |
| PDF render rate | 10/hr | `pdf_limiter` sliding window (WeasyPrint is very heavy) |
| Skew-T / hodograph render rate | 60/hr | `plot_limiter` sliding window (combined budget) |

A held refresh shows as `queued` with stage `waiting_for_own` ("Waiting for your other briefing refresh to finish") on `/refresh/status`; on the stream it is the first `progress` event, a label every client already renders, so no client change was needed. The queued endpoint answers `waiting_for_own: true` and the MCP / ChatGPT connectors quote ~4 min instead of ~2. Its `queue_wait_seconds` includes the hold. The daily refresh quota counts admitted jobs, so it holds for requests made one after another; requests in the same instant can each pass it (at most the admitted cap), the trade-off accepted for not refusing back-to-back legs.

`RefreshRegistry` (in-memory, mirrored into `briefing_refresh_jobs` so an interrupted refresh survives a restart — see [refresh-durability.md](./refresh-durability.md)) tracks active refreshes by flight and user, queue depth, and timing. Each `RefreshEntry` carries `user_id` for per-user accounting. `GET /api/admin/metrics` returns live queue state + 24h/7d/30d timing statistics. `GET /api/refresh/stats` returns 7-day average refresh time (public, used by frontend progress hint).

### Refresh Progress UX

During a refresh, the SSE stream and freshness bar show:
- Pipeline stage labels with progress percentage (14 stages, 5%–95%; `_STAGE_LABELS`/`_STAGE_PROGRESS` in `api/packs.py`)
- **"You can close this page"** hint with average refresh time (from `/api/refresh/stats`)

The old per-refresh **"Email me when done"** checkbox (`?notify_email=` / `force_email`) is **gone**. Completion notification is now an account-level preference (email + APNs push channels, scope, change-only) dispatched from the single post-commit sink `api/packs.py::_notify_refresh_complete` → `notify/dispatch.py`, which covers every refresh path (auto / in-app / Siri / MCP). Don't reintroduce a per-request email flag — see [ios-app-briefing-notifications.md](./ios-app-briefing-notifications.md) for the WHEN/HOW split. `POST /api/flights/{id}/packs/{ts}/email` (an explicit user-initiated send) is a separate thing and still exists.

## Auto-Refresh Scheduler

Background scheduler (`scheduler.py`) polls every 10 minutes for flights with `auto_refresh=True` that are due.

**Scheduling formula**: `next_due = min(next_regular, flight_start − 2h)` where `next_regular` is the next occurrence of the user's preferred hour (`auto_refresh_hour`, defaulting to `departure_time.hour − 1`) after the last refresh.

**Model-update-aware timing (issue #192)**: the `next_regular` term may be *deferred* a bounded amount so a briefing rides an imminent horizon-extending model run instead of being stale-at-birth. `_defer_regular_for_model_update` (in `scheduler.py`) consults the freshness `MarkerStore` for the next ECMWF full-horizon (00/12Z, 192h) delivery (~06:40 / 18:40 UTC; the shorter 06/18Z cycles, which reach 144h, are excluded via `registry.next_full_horizon_run`). If the regular slot falls within `_MODEL_UPDATE_WAIT_WINDOW` (2h) *before* that delivery, the slot is pushed to `delivery + 20m`, capped at `slot + 2h30m` (so a slipping run never delays indefinitely). It **only ever defers**, never touches the preflight term, and is gated to slots `≥ 2` calendar days before the flight (never day-of / day-before — timeliness wins). Two levers drive whether it applies: the silent NULL-`auto_refresh_hour` default (snaps the `departure − 1` majority out of the pre-delivery dead-zone) and the opt-in account toggle `defer_email_for_model_update` (default off) for explicit-hour users.

**Behavior**:
- Skips flights whose start time has passed
- Checks data freshness before refreshing (skips if models unchanged)
- Uses `RefreshRegistry` to prevent concurrent refreshes
- Notifies via the shared `_notify_refresh_complete` sink (email + push, per user prefs) — the scheduler no longer sends mail itself
- **The T-2h preflight slot always produces a brief (#753).** `_is_preflight_slot` marks a due flight whose `flight_start − 2h` has passed with no auto-refresh since; for it the ordinary notification is suppressed (`_auto_refresh_one(notify=False)`) and `_flight_day_brief` sends the observed-first **flight-day brief** whether the gate ran a full refresh or declined. Before #753 a gate decline there sent nothing, because `last_auto_refresh_at` (written on a skip too) consumed the slot. A raised pipeline failure still sends nothing and retries next cycle, as before. Preflight legs are kept out of the trip coalescing window. See [ios-app-briefing-notifications.md](./ios-app-briefing-notifications.md#flight-day-brief-753).
- Records `last_auto_refresh_at` timestamp after each refresh (a gate skip included)

**Integration**: started as an `asyncio.Task` from the FastAPI app lifespan (30s startup delay).

## Encrypted Credential Storage

Autorouter credentials encrypted at rest using Fernet symmetric encryption.

- Key: `CREDENTIAL_ENCRYPTION_KEY` env var
- Encrypt on write (settings save), decrypt on read (GRAMET fetch)
- If key is lost, users re-enter credentials (no recovery needed)

## Feedback Triage Sandbox

The feedback-triage worker (`python -m weatherbrief.triage process`) feeds
**attacker-authored** feedback text into `claude -p` with Read/Grep/Glob enabled.
To contain prompt-injection (security-audit finding C1), it runs as a dedicated,
OS-isolated `triage` system user on the droplet — NOT as the app user. Three
layers: a sparse source checkout (no `.env`/`configs` beyond `configs/triage/`),
a Unix user that can't read secrets outside its sandbox dir, and a scoped MySQL
user (`weatherbrief_triage`) limited to `users` (read), `feedback` (read/update),
`cost_ledger` (insert). Code tripwire `_assert_sandboxed()` refuses to run as any
other UID unless `TRIAGE_ALLOW_UNSAFE=1`. Full droplet setup + ongoing-ops
runbook lives in **[triage-sandbox.md](./triage-sandbox.md)**.

## Deploying to Server

### First-time setup

```bash
git clone https://github.com/roznet/flyfun-weather.git && cd flyfun-weather
docker exec -i shared-mysql mysql -u root -p < deploy/03-create-weatherbrief-db.sql
# write .env (ENVIRONMENT=production, DATA_DIR, AIRPORTS_DB, HOST_* mounts: plain config)
# and .env.secrets (DATABASE_URL, API keys, JWT/encryption keys): see .env.sample / .env.secrets.sample
# put nav.db (built by euro_aip) where AIRPORTS_DB points — prod: under /mnt/flyfun_data, not the project dir
docker compose up -d --build && docker exec weatherbrief alembic upgrade head
# Caddy: see gotcha below
```

**Caddy gotcha**: the *deployed* site files live in the **private `digitalocean` config repo**, not in this repo's `deploy/`. `deploy/*.caddy` here is the reference copy that `/code-review` checks the CSP against — copying it straight over the file in that repo can clobber edits made there, so diff first. Commit and push there, then on the droplet `cd ~/digitalocean && git pull && shared-infra/caddy/reload.sh`, which validates before reloading and needs no sudo.

### Updating

`git pull && docker compose up -d --build`, then `docker exec weatherbrief alembic upgrade head` if there are new migrations. Use the `/deploy` skill — it runs the pre-flight checks and stops for confirmation.

### Maintenance and outage page

When the app can't answer, Caddy answers for it (`handle_errors` in `deploy/weather.flyfun.aero.caddy`): a 502/504 when the backend is down or restarting, a 503 when the maintenance switch is on. API paths (`/api`, `/mcp`, `/oauth`, `/auth`, `/health`) and `Accept: application/json` get `status.json`, browsers get `status.html`, both from `~/www/weather-status` on the droplet. An app that answers with its own 5xx is passed through untouched.

- **Switch:** the file `~/www/weather-status/MAINTENANCE_ON`. Caddy checks it per request, so no reload. While it exists, every request except `/.well-known/*` gets the 503 page, even if the app is up (e.g. mid-migration).
- **Text:** default is a generic "temporarily unavailable", so a crash or a deploy restart is covered with no action. `scripts/ops/maintenance.py on --until 14:30 [--message …] [--keep-app-up]` writes a maintenance sentence (+ estimate) and flips the switch; `off` removes it and restores the generic text (and is the first-time install); `status` shows what's live. `--keep-app-up` leaves the maintenance sentence in place for any later outage until `off`; a past `--until` is refused. Each write is checked against the public `/health`.
- **Contract** (`status.json`): `service_status` (`maintenance` | `unavailable`), `detail` (the sentence, under FastAPI's error key so app builds that predate the banner still show it), `until` (ISO UTC or null), `updated_at`.
- **Clients:** iOS (`ServiceStatusStore`), Android (`ServiceStatusMonitor`) and web (`service-status.ts`: `apiFetch`, plus a same-origin `fetch` observer installed by `renderUserInfo` for the pages that use plain `fetch`) parse it, show one app-wide banner with the sentence and clear it on the next 2xx. The error stays a plain `serverError(code, sentence)` so every existing 5xx retry decision is unchanged. On iOS a 502/503/504 counts as transient (caches and offline queues take over) only when it is the status page or an empty/HTML body; the app's own JSON 503s ("Server busy…") stay ordinary errors. Android already treated all 5xx as transient for its cache fallback.

### Key files

| File | Purpose |
|------|---------|
| `Dockerfile` | App image (node build stage → python:3.13-slim, non-root UID 2000) |
| `docker-compose.yml` | `weatherbrief` (8020) + `weatherbrief-mcp` (8021), mounts, 5G limit, journald |
| `deploy/weather.flyfun.aero.caddy`, `deploy/mcp.flyfun.aero-weather.caddy` | Reference Caddy sites (headers, CSP, `.well-known` responders) |
| `deploy/weather-status/status.html`, `scripts/ops/maintenance.py` | Status page for outages and maintenance (see below) |
| `deploy/03-create-weatherbrief-db.sql` | MySQL database + user creation template |
| `deploy/hosts.json`, `deploy/mysql-baseline.json` | Deployment-private inventories (gitignored; `.example.json` siblings are tracked and document the fields) |
| `alembic.ini` + `alembic/` | Schema migrations (prod only) |

### Environment variables

Config and secrets are split: plain settings in `.env`, secrets (anything that would hurt if public: API keys, passwords, `JWT_SECRET`, `CREDENTIAL_ENCRYPTION_KEY`, `DATABASE_URL` with its password) in `.env.secrets`, each key in exactly one file. `weatherbrief.envfiles.load_env()` is the one loader for app, CLIs and scripts (environment first, then `.env`, then `.env.secrets`; missing files skipped); docker compose passes both files to both services (`.env.secrets` optional until prod is switched). In the owner's setup `.env.secrets` is sops-encrypted in the config repo and decrypted on the host by syncfiles; samples: `.env.sample`, `.env.secrets.sample`.

| Variable | Required | Default | Notes |
|----------|----------|---------|-------|
| `ENVIRONMENT` | Yes (flyfun-common 0.6.20) | none | `production` for Docker/MySQL, `development` for a local setup without login |
| `DATABASE_URL` | Prod only | — | MySQL connection string |
| `DATA_DIR` | No | `data` | Artifact storage root |
| `AIRPORTS_DB` | Yes | — | Path to `data/nav.db` (built by euro_aip) |
| `OPENAI_API_KEY` | For LLM digest | — | |
| `ANTHROPIC_API_KEY` | For LLM digest | — | |
| `AUTOROUTER_USERNAME` | For GRAMET | — | Fallback; per-user creds preferred |
| `AUTOROUTER_PASSWORD` | For GRAMET | — | Fallback; per-user creds preferred |
| `CREDENTIAL_ENCRYPTION_KEY` | Prod only | derived from JWT_SECRET in dev | Fernet key |
| `ADMIN_EMAILS` | Prod only | — | Comma-separated admin emails |
| `PUBLIC_BASE_URL` | Prod only | — | `https://weather.flyfun.aero`. flyfun-common builds emailed sign-in links and OAuth redirect URIs from it; email sign-in answers 503 in production without it |
| `ALLOWED_ORIGINS` | No | — | Extra origins (comma-separated) allowed to send cookie-authenticated unsafe requests; the Origin check only logs for now |
| `FLYFUN_SIGNUP_ALLOWED_DOMAINS` | No | — | Comma-separated email domains exempt from the per-domain signup limits (clubs, companies; subdomains included). `FLYFUN_SIGNUP_ALLOWED_DOMAINS_FILE` = same, one per line in a file |
| `RESEND_API_KEY` | No | — | Resend email API key (falls back to SMTP if absent) |
| `RESEND_FROM` | No | — | Resend sender address |
| `RESEND_REPLY_TO` | No | — | Resend reply-to address |
| `APNS_KEY_P8` / `APNS_KEY_P8_PATH` | For iOS push | — | .p8 signing key, inline (raw or base64) or by path |
| `APNS_KEY_ID`, `APNS_TEAM_ID`, `APNS_BUNDLE_ID` | For iOS push | — | All three required; iOS push is a no-op if any is missing |
| `FCM_SERVICE_ACCOUNT_JSON` / `FCM_SERVICE_ACCOUNT_PATH` | For Android push | — | Firebase service-account JSON (raw or base64) or path; alternatively set discrete `FCM_PROJECT_ID`, `FCM_CLIENT_EMAIL`, `FCM_PRIVATE_KEY`. Android push is a no-op if missing |
| `HOST_DATA_DIR` / `HOST_ECMWF_GRIB_DIR` / `HOST_SNAPSHOT_INBOX` | Prod only | `./data…` | Host paths bind-mounted into the container (prod: under `/mnt/flyfun_data`, NOT the project dir) |
| `SNAPSHOT_INBOX_DIR` | No | `/app/snapshot_inbox` | Where `verify ingest-artifact` reads compute-node snapshots |
| `HOST_CELLS_INBOX` | Prod, with cells | `./data/cells_inbox` | Host dir the home node's cells loop rsyncs display files into (#656). Prod `/mnt/flyfun_data/weather/cells_inbox`, `dockerapp:dockerapp` mode 2770 like the snapshot inbox (the ssh user is in `dockerapp`, not `weatherdata`) — the app moves files out of it |
| `HOST_HEWSON_INBOX` | Prod, with Hewson offload | `./data/hewson_inbox` | Host dir the home node mirrors its Hewson NPZs into (`rsync --delete`). Prod `/mnt/flyfun_data/weather/hewson_inbox`, `dockerapp:dockerapp` 2770; mounted `:ro` |
| `HEWSON_INBOX_DIR` | No | `/app/hewson_inbox` | Container path of that inbox. Offload is in use once it holds a model dir; otherwise the 08Z/20Z precompute runs locally with no wait |
| `HOST_ATMOS3D_INBOX` | Prod, with the 3D Synoptic view | `./data/atmos3d_inbox` | Host dir the home node mirrors its `atmos3d/` tree into (`rsync --delete`, #1071). Like the Hewson inbox: `dockerapp:dockerapp` 2770, mounted `:ro` |
| `ATMOS3D_INBOX_DIR` | No | `/app/atmos3d_inbox` | Container path of that inbox; the ingest loop (every 10 min, `DISABLE_ATMOS3D_INGEST=1` to stop) copies complete runs into `DATA_DIR/atmos3d` and purges runs older than 48 h. See [atmos3d.md](./atmos3d.md) |
| `HEWSON_INGEST_HEALTHCHECK_URL` | No | — | Deadman for the Hewson ingest: pinged when the node delivered every model, `/fail` when the droplet falls back |
| `CELLS_INBOX_DIR` | No | `/app/cells_inbox` | Container path of that inbox; set to a local path on a dev server |
| `WB_CELLS_INGEST_ENABLED` | No | off | `1` ingests the cell overlay into `DATA_DIR/observed/cells/display` (24 h) and serves `/api/observed/cells/*`; off → endpoints say `disabled`. See [cells-overlay.md](./cells-overlay.md) |
| `WB_LIMIT_FUTURE_FLIGHTS`, `WB_LIMIT_FLIGHTS_PER_DAY`, `WB_LIMIT_AUTO_REFRESH_FLIGHTS`, `WB_LIMIT_PROFILES`, `WB_LIMIT_TRIPS`, `WB_LIMIT_PUSH_DEVICES`, `WB_LIMIT_REFRESHES_PER_DAY`, `WB_LIMIT_REFRESHES_PER_FLIGHT_PER_DAY`, `WB_LIMIT_TRIP_SUMMARIES_PER_DAY` | No | 50, 40, 15, 30, 50, 10, 100, 24, 20 | Per-user limits; `0` disables one. See [Per-user limits](#per-user-limits) |
| `WB_LLM_DAILY_BUDGET_USD` | No | `25` | Service-wide daily LLM spend before non-admin AI generation pauses until midnight UTC; `0` disables |
| `WB_REFRESH_MAX_ATTEMPTS` | No | `2` | Total attempts per briefing refresh, counting the original run. `1` disables resume-after-restart; see [refresh-durability.md](./refresh-durability.md) |
| `DISABLE_REFRESH_RESUME` | No | — | `1` skips the boot-time reconciliation pass entirely (rows are still written) |
| `VERIFICATION_ARCHIVE_ENABLED` | No | `0` | #522 Phase 2. `1` runs the Parquet archive writer from the daily retention loop and makes the 10-day snapshot prune archive-gated. The `verify archive` CLI works regardless. Prod: `1`. See [verification-data-tiering.md](./plans/verification-data-tiering.md) |
| `VERIFICATION_RAW_RETENTION_DAYS` | No | `9999` (disabled) | #522 Phase 3. Online window for raw obs/scores/TAF scores. Prod: `90`. Also makes the Historical tab read pruned months from the archive |
| `VERIFICATION_PRUNE_REQUIRE_ARCHIVE` | No | `1` | Safety belt: no verified `archive_manifest` row → no delete, and the snapshot prune stalls on unarchived days. Only turn off if abandoning the archive |
| `VERIFICATION_MONTHLY_ROLLUP_ENABLED` | No | `0` | #522 Phase 4. `1` rolls completed months into `verification_monthly_stats` from the daily table |
| `VERIFICATION_DAILY_STATS_RETENTION_MONTHS` | No | `0` (keep) | #522 Phase 4 follow-up. Prunes `verification_daily_stats` older than N months. Enable only after monthly rollups are validated against the daily data |

## References

- Server infra: `~/Developer/private/digitalocean/CLAUDE.md` (also the source of truth for deployed Caddy files)
- Resolving hosts/paths in runbooks: `scripts/ops/hosts.py`, explained in [references/deployment-paths.md](./references/deployment-paths.md)
- Briefing notifications (push/email/badge semantics): [ios-app-briefing-notifications.md](./ios-app-briefing-notifications.md)
- Architecture: [architecture.md](./architecture.md)
- Data models: [data-models.md](./data-models.md)
- Cost attribution: [cost-attribution-design.md](./cost-attribution-design.md)
- Feedback triage sandbox (setup + ops runbook): [triage-sandbox.md](./triage-sandbox.md)
