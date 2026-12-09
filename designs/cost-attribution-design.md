# Cost Attribution

> Full transparency on what each briefing costs to produce — infrastructure, API calls, LLM tokens, storage

## Intent

Radical cost transparency, not monetization. Every briefing's real cost is computed in USD and shown to users. The service is free and sponsored by the operator. If costs outgrow sponsorship, voluntary **donations** offset them (Stripe, web-only, multi-currency — **live in prod since 2026-06-19**, see [Donations (Stripe)](#donations-stripe) below); users always see actual costs, in their local currency. Donations are tracked in a dedicated `donation_ledger`. (The old per-user `spending_limit` spend balance has been fully retired — see [`spending_limit` retired](#what-spending_limit-was--now-retired).)

## Architecture

```
costs.py                  — Pure cost computation (no DB/IO): per-briefing + program-wide
api/credits.py            — Cost API: charge, query, admin config, program report, transparency
api/packs.py              — Hook: _charge_briefing_cost() called after each refresh
db/models.py              — CostConfigRow (weather-specific rate card)
web/ts/admin-cost-view.ts — Admin "Cost" tab: program report + rate-card editor
web/cost-summary.html     — Program cost + viewer's own usage (admin-gated; → Settings later)
tests/test_costs.py       — Formula arithmetic tests (per-briefing + program)
tests/test_cost_report_api.py — Report endpoint + config auto-sum integration tests
```

The ledger itself (`CostLedgerRow`) lives in **flyfun-common** — shared across all apps. Weather writes to it via `flyfun_common.costs.record_cost()`.

### Data Flow

```
Briefing refresh completes
  → _measure_pack_size() calculates artifact bytes
  → log_briefing_usage() records usage row (incl. result_size_bytes)
  → _charge_briefing_cost():
      1. Load active CostConfigRow
      2. compute_cost() → CostBreakdown (pure math)
      3. charge_briefing() → record_cost() to shared cost_ledger
```

Cost computation failures are caught and logged — they never block the briefing.
`charge_briefing()` only appends the cost row now — the old `spending_limit`
decrement + `$5` auto-reload churn was removed (issue #186), so there is no
per-user balance write and no `topup`/auto-reload noise in the ledger.

## Cost Formula

```python
# cache_read/cache_write are SUBSETS of input_tokens (langchain-anthropic reports
# one total that already includes them), clamped so a provider-side reporting
# change can never drive uncached negative and silently refund a user.
cached   = min(cache_read + cache_write, input_tokens)
uncached = input_tokens - cached

token_cost = (uncached    / 1000) × rate_input
           + (cache_read  / 1000) × rate_input × cache_read_multiplier   # 0.1x
           + (cache_write / 1000) × rate_input × cache_write_multiplier  # 2x @ 1h
           + (output_tokens / 1000) × rate_output

est = max(estimated_monthly_briefings, 500)   # floor
infra_share = (droplet_monthly + misc_monthly) / est
subscription_share = subscriptions_monthly / est
storage_cost = (result_size_bytes / 1 GB) × disk_cost_per_gb_monthly

subtotal = token + infra + subscription + storage
margin = subtotal × (margin_percent / 100)
total_usd = subtotal + margin
```

## Program Cost Report

The per-briefing formula amortizes fixed cost over a *fixed estimate* (`est`), so the
amortized share rarely matches what the operator actually pays. For program-wide
reporting (admin "Cost" tab + the cost-summary page) we instead compute fixed and
variable cost separately, in `compute_program_cost()`:

```python
months = window_days / 30
fixed_prorated = (droplet + misc + Σ subscription_details) × months   # real cost, prorated
variable       = Σ (token_cost_usd + storage_cost_usd) over the window  # actuals from ledger
subtotal       = fixed_prorated + variable
margin         = subtotal × (margin_percent / 100)                      # margin kept (decision)
total          = subtotal + margin
cost_per_briefing = total / num_briefings   # 0 when none
cost_per_user     = total / num_users        # distinct briefing users in window
```

- **Fixed** comes straight from the rate card, prorated by `window_days/30` and broken
  out per line (server, misc, each `subscription_details` item). Decoupled from the
  per-briefing amortization so it reflects reality.
- **Variable** is the actual token + storage cost summed from each briefing's stored
  `detail_json` over the window — independent of the current rate card.
- **Margin is included** in headline totals (product decision — keeps reported numbers
  consistent with the ledger's intent).
- At low briefing volume, `cost_per_briefing` is dominated by fixed cost (e.g. 40
  briefings/mo → ~$1.89 each vs the ~$0.12 amortized per-briefing charge). That gap is
  the point of the report.

`ProgramCostReport` (frozen dataclass) → `program_report_to_dict()` for the API.

### Other LLM spend (non-briefing ledger categories, #741)

Per-call LLM features write their own ledger rows priced by `compute_call_cost`
(not `compute_cost`): `category="live_highlight"` (reference_id = flight id),
`category="trip_summary"` (reference_id = trip id) and `category="dwd_translate"`
(user `system`, one row per translator call; cache hits write nothing, #922).
`credits.other_llm_spend(db, since, user_id)` aggregates every category except
`briefing`/`topup`/`node` into
`{total_usd, calls, by_category, by_day (UTC, newest first), by_user}`.

- **Admin-only, shown apart.** The endpoint attaches it as `other_llm` *next to*
  the program report dict and the per-user costs response; it never enters
  `ProgramCostReport`, `_cost_since`, `_briefing_ledger_rows` or the donations
  helpers. Reason: the program report drives donation economics, and a
  "per briefing" figure inflated by highlight ticks would be wrong; also we
  don't attribute an experimental feature's cost to pilots. Flip this by
  summing `other_llm` into the variable side, knowing it moves every
  pilot-facing per-briefing number.
- **Gap left open:** the pilot's own `recent_transactions` list
  (`get_recent_transactions`) has no category filter, so highlight rows already
  appear there while the pilot's totals exclude them.

## External API call accounting (`api_usage_log`)

`api_usage_log` (`ApiUsageRow`) records provider calls per pipeline run:
`api_calls` is HTTP requests, `weighted_calls` (migration 114) is what the
provider bills. The two diverge by orders of magnitude for Open-Meteo, which
bills fractional calls: per location `max(1, v/10 × max(1, days/14))` with
`v` = variables × models, summed over locations. A briefing's route fetch is a
handful of requests but thousands of billed calls; counting requests hid a 13.6× plan
overage (#910). Read `weighted_calls` against the plan, never `api_calls`.

- **Weight is computed once, at the HTTP choke point.**
  `fetch.open_meteo.request_weight(params)` is a port of the server's
  `calculateQueryWeight`; `OpenMeteoClient._send_with_network_retry` bills
  every attempt (retries included) into a lock-protected `call_weight`.
  Accounting never fails a fetch: an unparseable time window bills the
  7-day default with a warning, and every usage write is on its own session
  with errors swallowed.
- **`open_meteo_meter()`** — a ContextVar meter for callers that don't hold the
  client. A client binds to the meter active at *construction*, so pool
  threads count when the client was built inside the block or the thread runs
  under `copy_context()`. Used by alternates (a separate `alternates` row next
  to `briefing`), the time scan (`time_scan` / `time_confirm`), the standalone
  cycle (`verification`) and the Hewson precompute.
- **Pipelines logged:** `briefing`, `alternates`, `time_scan`, `time_confirm`,
  `verification`, `hewson_precompute`, `airport_profile`, and the CLIs
  (`hewson_precompute` / `hewson_cli`, `frontal`), which meter their whole run
  in `main()` and log through `log_api_usage_detached` (#922).
- `NULL` `weighted_calls` = written before migration 114; summaries sum only
  the weighted rows.
- `origin` (migration 115): `NULL` = recorded by this server; a node name =
  uploaded by that node. `/api/admin/api-usage` labels NULL as `prod` and adds
  `by_origin` per period. The Open-Meteo dashboard should equal the sum of the
  origins (one key on every machine); the difference is usage nobody records.

## Node usage upload (#922)

Dev laptops and the Mac mini spend on the same Open-Meteo key and Anthropic
account but write usage to their *own* DB. `weatherbrief/node_usage.py` moves
it to prod over HTTP — one mechanism for every node. Rejected: direct writes
to prod MySQL (schema skew, DB exposure), prod pulling (laptops unreachable,
mini LAN-only), piggybacking on the snapshot artifact (misses dev).

- **Node side:** `python -m weatherbrief.node_usage push` (the mini runs it
  after its artifact push, a step of `flyfun-forecast-eu.sh` in roznet/scripts; a dev server runs it at startup + hourly via
  `scheduler.run_usage_push_loop`). Configured by `WB_USAGE_PUSH_URL` +
  `WB_USAGE_PUSH_TOKEN`; ignored when unset or on `ENVIRONMENT=production`.
  The node's `api_usage_log` (own rows only, `origin IS NULL`) and weather
  `cost_ledger` (all but `topup`) are the outbox. It reads prod's high-water
  mark per table, then POSTs batches of 500. Never raises, exits 0 (`--strict`
  for 1): a failure only delays, the next run resends from the mark. Rows
  are normalised to the wire limits the API enforces (names lowercased,
  text clipped); a row over the per-row caps is skipped with an error log,
  never sent, since one refused row would 422 its batch on every run. The
  first push uploads the node's whole history (`--since` limits it).
- **Node identity:** a UUID in the node DB (`instance_settings.node_db_id`),
  not a file, so a recreated DB starts a new id space instead of colliding.
  `worktree_init.py --fork-db` deletes it from the copy for the same reason,
  and sets `push_floor:<table>` to the copy's max ids so the fork's fresh id
  never re-sends main's copied rows (it pushes only what it records itself).
- **Prod side:** `api/usage_ingest.py`, `GET /api/admin/usage/ingest/watermark`
  and `POST /api/admin/usage/ingest`. Explicit JSON rows (not ORM dumps), so
  node and prod may run different SHAs. `node_usage_ingest`
  `UNIQUE(node_db, source_table, local_id)` makes re-sends no-ops; a node DB id
  already used by another origin is a 409. Timestamps stay the node's.
  `node_usage_ingest` is kept forever, like the rows it points at (a few rows
  per node cycle).
- **What lands:** `api_usage_log` rows with `origin`, user/flight dropped
  (node ids mean nothing here). `cost_ledger` rows as `category="node"`,
  original `action` kept, `user_id="system:<origin>"`, provenance + the node's
  detail in `detail_json`. Never `briefing`: that would inflate the
  per-briefing figures behind donation economics. A node *briefing* row goes
  at its token cost only, re-priced from its `briefing_usage` tokens at list
  price (`compute_call_cost`; fallback `token_cost_usd`), never its `cost`:
  that is the pilot total (tokens + the node card's fixed-cost shares +
  margin), which would count prod's fixed costs and margin twice and bake in
  a stale node card (dev's billed 5.5 digests at 4.6 rates, 19x on 10-25).
- **Reporting:** node cost is *program* cost, not briefing cost.
  `ProgramCostReport.variable_node_usd` is inside `variable_usd` and the total
  (margin applied like every line) but out of `cost_per_briefing_usd`,
  `cost_per_user_usd` and `impact.economics_from_report` (donation pages
  unchanged). The admin cost table shows a "Dev & compute nodes" row inside
  Variable and its per-unit rows divide the total without it. Not in
  `other_llm` (that is pilots' side calls).
- **Auth:** `mint-token --origin <name>` (run on prod) creates an `ff_` token
  on the service account `system:<name>` with scope `usage:ingest` only, and
  the account's unapproved `users` row (prod's `api_tokens.user_id` keeps an
  FK to `users` from migration 007). The
  origin comes from the token, not the payload. The endpoints read the bearer
  themselves and refuse anything without that scope, admin tokens and
  sessions included; flyfun-common's scope registry has no paths for it, so
  the token reaches nothing else. Per-row caps ($50, 10M weighted calls) bound
  what a leaked token could append.
- **Evals:** `run_digest_eval.py`, `replay_prod_digests.py` and
  `run_longrange_eval.py` write one `node`/`eval` row per run
  (`node_usage.record_eval_cost`) at the cost they computed themselves — the
  eval's 5-minute cache tier never goes through the production pricing path.

## DB Schema

### cost_ledger (shared, in flyfun-common)

| Column | Type | Notes |
|--------|------|-------|
| id | INT PK | auto |
| user_id | VARCHAR(64) | indexed, no FK (survives user deletion) |
| service | VARCHAR(64) | `"flyfun-weather"`, `"flyfun-maps"`, `"flyfun-forms"` |
| action | VARCHAR(64) | `"briefing"`, `"topup"`, `"chat"`, `"generate"` |
| cost | FLOAT | Always positive USD. Topups have cost=0.0 |
| metadata_json | TEXT NULL | Lightweight context (token counts, model) |
| created_at | DATETIME(tz) | |
| category | VARCHAR(32) NULL | `"briefing"`, `"topup"` |
| description | VARCHAR(256) NULL | Human-readable |
| detail_json | TEXT NULL | Rich breakdown (weather's CostBreakdown JSON) |
| reference_id | VARCHAR(128) NULL | App-level FK as string (e.g. briefing_usage_id) |

### cost_config (weather-specific, versioned admin rate card)

| Column | Type | Default |
|--------|------|---------|
| id | INT PK | auto |
| active_from | DATETIME(tz) | now() |
| active_until | DATETIME(tz) | NULL = currently active |
| config_json | TEXT | serialized `CostConfig` |

Since migration 028 the rate card lives entirely in `config_json` (one row per
version) — adding a cost dimension means adding a field to the `CostConfig` dataclass,
no migration. The serialized `CostConfig` keys: `token_cost_per_1k_input`,
`token_cost_per_1k_output`, `droplet_monthly_usd`, `misc_monthly_usd`,
`subscriptions_monthly_usd`, `subscription_details` (dict, itemized),
`disk_cost_per_gb_monthly`, `estimated_monthly_briefings`, `margin_percent`,
`cache_write_multiplier`, `cache_read_multiplier`.

The two cache multipliers scale `token_cost_per_1k_input` for Anthropic prompt
caching: a cache write bills at 2x on the 1-hour TTL the digest uses (1.25x on
the 5-minute tier), a cache read at 0.1x.

### TTL ↔ write multiplier are coupled by derivation

A cache write's price depends on the TTL it was written with, and **nothing
downstream records which TTL produced a write** — cost is computed later, in
`_charge_briefing_cost()`, from a `briefing_usage` row that has only the token
count. So a TTL change that the multiplier doesn't follow mis-prices every
digest's writes by 60%, silently: no test fails, no log line.

The defence is derivation, not documentation (issue #535):

```
costs.DIGEST_CACHE_TTL = "1h"                 # the TTL the charging path writes with
costs.CACHE_WRITE_MULTIPLIERS = {"5m": 1.25, "1h": 2.0}   # the only price table
CostConfig.cache_write_multiplier = CACHE_WRITE_MULTIPLIERS[DIGEST_CACHE_TTL]
_system_content(..., ttl: str = DIGEST_CACHE_TTL)         # single call site default
```

- Move `DIGEST_CACHE_TTL` and the write price follows automatically.
- An unpriced TTL (`"30m"`) raises `ValueError` at the call site rather than
  billing at the wrong tier — a new Anthropic tier has to be priced first.
- `tests/test_costs.py::TestCacheTtlPricingCoupling` pins the table against
  Anthropic's published premiums and asserts the digest writes at the TTL the
  rate card prices. `test_llm_digest.py` keeps a literal `"1h"` assertion as a
  tripwire so a TTL change is a deliberate act.
- The eval (`scripts/run_digest_eval.py`) overrides to `"5m"` — legitimate only
  because a burst never expires *and* an eval writes no ledger row.
- For the record, 5m is not the cheaper bet in prod: replayed arrival gaps give
  a 20.0% hit rate against a 21.7% break-even, i.e. it bills more than not
  caching at all. Break-even is `(w - 1) / (w - 0.1)`.

A rate-card row can still override `cache_write_multiplier` (the DB wins over
the derived default). `update_cost_config` logs a warning when a submitted
value disagrees with `DIGEST_CACHE_TTL` rather than rejecting it, since the
operator may be modelling a price change. Note the active prod row carries no
cache keys at all, so both multipliers come from the dataclass defaults.

Note the admin cost-config form in `web/ts/admin-cost-view.ts` enumerates its
fields explicitly and does not yet render these two, though
`update_cost_config` already accepts them (it derives its allowed keys from the
`CostConfig` dataclass).

### `cache_saving_usd` — what caching bought

`CostBreakdown.cache_saving_usd` (and `ProgramCostReport.cache_saving_usd`)
report the cached tokens priced at 1x minus what they actually billed:

```python
saving = (cache_read + cache_write) * rate
       - (cache_read * read_mult + cache_write * write_mult) * rate
```

Reporting only — it is *already inside* `token_cost_usd` / `variable_token_usd`
and must never be added to a subtotal. Negative on a pure cache write (2x is a
real surcharge); the value is not floored. `detail_json` is schemaless, so this
was purely additive — **no migration**. Rows charged before the field existed
have no key, and every reader (`_program_variable_and_counts`, the per-user
aggregate in `api/admin.py`, both frontends) keeps *absent* distinct from a
measured `0.0`: `None`/omitted renders as nothing rather than "caching saved
$0.00", which would be a lie about untracked history.

Versioned: updating creates a new row, deactivates the previous. History queryable.
`subscriptions_monthly_usd` is kept in sync server-side as the sum of
`subscription_details` on PUT.

## API Endpoints

| Endpoint | Method | Auth | Purpose |
|----------|--------|------|---------|
| `/api/user/credits` | GET | User | Cost summary: total, this month, this week, recent transactions |
| `/api/admin/cost-config` | GET | Admin | Current active config |
| `/api/admin/cost-config` | PUT | Admin | Create new config version (auto-sums subscriptions) |
| `/api/admin/cost-config/history` | GET | Admin | All config versions |
| `/api/admin/cost-report` | GET | Admin | Program-wide report (`?window=7d\|30d`): fixed/variable/total + per-briefing/per-user, plus `other_llm` over the same window |
| `/api/admin/users/{id}/costs` | GET | Admin | Per-user cost detail, plus `other_llm` (all-time + this month, by category) |
| `/api/admin/usage/ingest/watermark` | GET | Node token (`usage:ingest`) | Highest local id received per table for `?node_db=` (#922) |
| `/api/admin/usage/ingest` | POST | Node token (`usage:ingest`) | Append a node's `api_usage_log` / `cost_ledger` rows, idempotent (#922) |
| `/api/transparency` | GET | None | Public pricing structure |

### GET /api/user/credits response

```json
{
  "total_cost_usd": 3.17,
  "cost_this_month_usd": 1.42,
  "cost_this_week_usd": 0.38,
  "total_briefings": 13,
  "recent_transactions": [
    {"id": 1, "timestamp": "...", "cost_usd": 0.1976, "category": "briefing",
     "description": "Briefing ($0.1976)", "breakdown": {...}}
  ]
}
```

## Frontend Integration

- **adapters/credits-adapter.ts**: `fetchCostSummary()`, `fetchTransparency()` — typed API client
- **adapters/admin-adapter.ts**: `fetchCostReport()`, `fetchCostConfig()`, `fetchCostConfigHistory()`, `updateCostConfig()` — program report + rate-card editing
- **user-costs-main.ts**: Admin per-user cost dashboard ("Other LLM" month/total cards beside the briefing ones) with stacked bar chart, transaction ledger with expandable USD breakdowns. Prompt-cache saving is shown as a line under the bar and a cell in the expanded breakdown — never a bar segment, since it is not a cost component
- **admin-cost-view.ts**: Admin "Cost" tab — program cost table (`GET /admin/cost-report/table`: Fixed / Variable / Usage rows × 7d / 30d / 365d columns; section header rows carry the subtotal; the margin is an "Extra" line inside Variable, applied to everything else incl. per-call LLM features; a column not fully covered by rate cards (before the first version, or a gap between versions; `rate_card_coverage`) is labelled "since … (Nd)" from the server's `covered_from`; Total includes per-call LLM features, so it differs from the donation-economics figure; a USD/EUR/GBP/CHF toggle converts the table and Other LLM spend at today's ECB rate from the response's `fx` map, display only, the rate-card editor stays USD) + "Other LLM spend" detail with its own 7d/30d toggle (category cards, collapsible by-day and by-user tables, 4-decimal USD, from `/admin/cost-report?window=`) + rate-card editor (itemized subscription rows with live subtotal, versioned save, config history)
- **cost-summary.html / cost-summary-main.ts**: Program cost (what it costs to run the service, fixed breakdown + composition bar + per-briefing/per-user economics) plus the viewer's own usage. Admin-gated now via `is_admin`; designed to move into a Settings tab + add a donation link + a public program endpoint later.

## Donations (Stripe)

> **Status: LIVE in prod since 2026-06-19** (issue #186). flyfun-common ships the
> shared Stripe/FX/ledger plumbing; weatherbrief adds the impact math, endpoints,
> webhook, and web UI. Going live was a config switch (set `STRIPE_SECRET_KEY` in
> env + restart — no redeploy), not a code change. Voluntary, unconditional
> donations to offset running cost. No perks, no goods/services in return — see
> "VAT & legal" below.
>
> The subsections below ("Architecture (proposed)", "API endpoints (proposed)")
> were written as a plan but are **all built and shipped** — read them as the
> as-built description; the file/endpoint inventory is current.

### Goals

- Accept one-time and recurring donations via **Stripe**, **web-only**.
- **Multi-currency**: donors pay in their local currency; USD stays the canonical
  accounting/reference currency. Costs are shown in the viewer's currency too.
- Show donors **impact, not raw amounts**: "your donation covers 1 user for ~8 months"
  / "covers ~3 users until the end of the year".
- Show the **community total**: "donations this year cover ~5 months of running costs"
  / "~4 users for a full year".

### What `spending_limit` was — now retired

`UserRow.spending_limit` used to be a **per-user spend balance** (not a donation
store): `charge_briefing()` decremented it per briefing and `_auto_reload()` reset
it to $5 with a $0 `topup` entry on hitting 0. It never blocked anything and was
never shown. It was write-only churn, and its only reader (flyfun-common's
`check_budget()`) was itself unused.

**Done — both steps shipped (issue #186):**

- **weatherbrief:** `charge_briefing()` no longer decrements or auto-reloads; it
  just records the cost row (no more `topup`/auto-reload noise). Verify: there is
  no `spending_limit`/`_auto_reload`/`with_for_update` anywhere in `src/`.
- **flyfun-common:** the `spending_limit` column is **dropped** from `UserRow`
  (folded into the `donation_ledger` migration, which already touched the shared
  `users` schema).

Donations are a different shape entirely — *money in* with currency, a Stripe reference,
and refund status — so they live in their own ledger (`donation_ledger`).

### Architecture (as built)

Money handling is cross-app, like `cost_ledger`, so it lives in **flyfun-common**:

```
flyfun_common/payments/stripe_client.py  — Stripe SDK wrapper: create Checkout Session, verify webhook
flyfun_common/payments/donations.py      — record_donation(), per-user + yearly aggregation queries
flyfun_common/fx.py                       — daily ECB rates (Frankfurter), USD<->local conversion, cache
flyfun_common/db/models.py                — DonationRow (+ FxRateRow cache)
```

Weather-specific pieces stay in weatherbrief (built):

```
weatherbrief/impact.py                    — donation impact math + usage_footprint (pure; margin-excluded run cost)
weatherbrief/donate_nudge.py              — donate-nudge gate + lifecycle (pure) — see plans/donate-nudge.md
weatherbrief/api/donations.py             — /checkout, /webhook, /me, /summary, /nudge
weatherbrief/api/credits.py               — build_program_report() (shared), fx block on /user/credits + /transparency
weatherbrief/api/preferences.py           — display_currency pref + fx_block_for_user() resolver
web/donate.html / ts/donate-main.ts       — donate page (amount/currency picker, impact, community total)
web/donate-thanks.html / donate-cancel.html — Stripe redirect targets
web/settings.html                         — display-currency picker + "Support" link (web-only)
tests/test_impact.py, test_donations_api.py, test_credits_changes.py
```

**Web-only:** the donate flow lives entirely in the web frontend (a standalone
`/donate.html` page + a Settings link); the iOS app binary must not surface a
donate button (App Store IAP rule). `/api/donations/me` is read-only and safe to
surface in-app later.

**Rollout order:** flyfun-common lands first (model + migration + Stripe/FX helpers),
then weatherbrief bumps the flyfun-common pin and adds the impact framing, endpoints,
webhook, and UI. A Stripe account (test-mode keys, a recurring product/price, a
registered webhook endpoint) is a manual prerequisite for the weatherbrief side.

### donation_ledger (shared, in flyfun-common)

| Column | Type | Notes |
|--------|------|-------|
| id | INT PK | auto |
| user_id | VARCHAR(64) NULL | indexed, no FK (survives user deletion; NULL = anonymous/logged-out donor) |
| service | VARCHAR(64) | app the donation came through (`"flyfun-weather"`) |
| amount | FLOAT | charged amount in `currency`, positive |
| currency | VARCHAR(3) | ISO 4217 as charged (`"EUR"`, `"GBP"`, `"USD"`) |
| amount_usd | FLOAT | converted to USD reference at donation time (for aggregation) |
| fx_rate | FLOAT | rate used, recorded explicitly so historical conversion is auditable |
| net_usd | FLOAT NULL | `amount_usd` minus Stripe fee, when known from the balance transaction |
| recurring | BOOL | one-time vs subscription |
| status | VARCHAR(32) | `"succeeded"`, `"refunded"` |
| provider | VARCHAR(32) | `"stripe"` |
| provider_ref | VARCHAR(191) | Stripe PaymentIntent / Checkout Session id — **unique** for webhook idempotency |
| created_at | DATETIME(tz) | indexed for yearly rollups |

> Migration uses `op.create_table` (works on SQLite + MySQL without batch mode);
> `provider_ref` capped at 191 chars for MySQL `utf8mb4` unique-index limits.

### Multi-currency & FX

- **USD is canonical.** Costs are computed and stored in USD; `cost_ledger` is unchanged.
- **Donor currency** is whatever Stripe charges (Checkout can present the donor's local
  currency). We persist `amount` + `currency` and convert to `amount_usd` *at the moment
  the webhook confirms*, using that day's rate, so historical totals don't drift with FX.
- **Display** of cost *and* donations in the viewer's currency is a presentation layer:
  API responses stay USD and carry an `fx` block
  (`{ "currency": "EUR", "rate": 0.92, "as_of": "2026-05-26" }`); the frontend formats.
  Single source of truth stays USD.
- **Rate source:** ECB daily reference rates via the free, key-less **Frankfurter** API
  (EUR-based — natural fit for a EU-primary app). Cached daily in `fx_rates` (or in-memory
  with a date guard); on fetch failure, fall back to the last cached rate. Weekends/holidays
  have no new ECB rate — reuse the latest available.
- **Display-currency preference:** add `display_currency` to `app_prefs_json` (e.g. `"EUR"`,
  `"USD"`, `"GBP"`, `"auto"`). Default derives from the existing `units_region`
  (`europe→EUR`, `us→USD`) or the browser locale; the user can override.

### Impact framing (pure, testable — like `costs.py`)

Donors see coverage, never "you gave $X". The framing is **retrospective**: a
donation *offsets cost already incurred*, it is not a forward prepayment (the
droplet/ECMWF/model bills are largely sunk + fixed, so a gift doesn't draw down
anyone's marginal bill). Verb policy, enforced in the phrasing layer:
**offset / contribute / cover / help cover** — never "pay for" or "fund your next
N months". Inputs come from the program cost report (`impact.py`,
`economics_from_report`):

```python
# Operator's real monthly run cost — margin EXCLUDED (donations cover real cost, not the buffer)
scale                = 30 / window_days
monthly_run_cost_usd = fixed_monthly_usd + variable_usd * scale
active_users         = num_users                         # distinct briefing users, 30d window
cost_per_user_month  = monthly_run_cost_usd / active_users           # guard active_users == 0
cost_per_briefing    = monthly_run_cost_usd / (num_briefings * scale) # margin-excluded, for "X briefings funded"
```

**Denominators (decided):**

- **Community = this calendar year.** `coverage_ratio = total_year_usd /
  (monthly_run_cost_usd * months_elapsed_this_year)` — donations-this-year ÷
  cost-incurred-this-year-so-far. Resets annually.
- **Personal = lifetime.** The user's whole relationship with the app: lifetime
  cost recomputed from `cost_ledger` on the true basis (`credits.user_usage_stats`,
  which also yields the realized **monthly burn rate** = true lifetime cost ÷
  months active — see "The ledger is not the true cost" below) vs lifetime
  donations (`get_user_total_usd`).

**Displayed donor total ≠ `total_usd × fx.rate`.** Each gift's `amount_usd` is
frozen at its own day's rate, so round-tripping the USD sum through today's rate
drifts with FX (#622: 2×100 € read 201,66 €). `/donations/me` therefore also
returns `total_local` — gifts in the display currency at face value, others via
USD at today's rate — and the donate-page headline renders that. The impact math
stays on `total_usd`.

#### Personal panel — retrospective with forward overflow

`impact.personal_impact()` returns a `PersonalImpact` with a `band`:

1. **`retrospective`** (`coverage_ratio < 1.0`, the normal case): "covers ~N
   months of your own usage so far" (donation ÷ burn rate) or, when the burn
   rate is too thin to round to a whole month, "covers ~Y% of what your usage
   has cost." "Your own usage" duration caps at a year — beyond 12 months it
   reads "covers over a year of your own usage so far" rather than "~3.3 years".
2. **`covers_others`** (own usage covered, but the whole site is *not*):
   "fully covers your own usage — plus ~N other pilots", where N = surplus ÷
   `cost_per_user_month`, **rounded to a whole number, minimum 1** (0.x rounds up
   to "another pilot"; never a fraction). This intermediate band stops us
   jumping to a future promise the moment a small footprint over-covers.
   **Overflow cap (`overflow_capped`):** once N would reach the *actual* active
   pilot count (equivalently the surplus ≥ 1 month of the whole platform) or the
   surplus ≥ 2 months, we never claim more pilots than exist — the phrasing
   switches to "…— and ~N months of running the whole service" (N = surplus ÷
   monthly run cost). Both thresholds read live from the report, so they
   self-adjust as the platform grows. `service_months` carries the value.
3. **`future`** (only once community `coverage_ratio ≥ 1.0` — `site_covered`):
   forward framing unlocks — "fully covers your own usage and helped others —
   and contributes ~N months toward the service ahead" (N = surplus ÷ monthly
   run cost).

All counts singularize ("~1 month", "~1 other pilot") so the page never renders
"~1 months". The prospective preview ladder (`choose_translation`) applies the
same pilot cap — the "N pilots for a month" framing only shows while N stays
below the active base — and caps "your own usage" at a year, spilling the
overflow into pilots: "covers ~1 year of your own usage + ~N other pilots"
(`_OWN_USAGE_CAP_MONTHS`).

#### Side calls are not briefings — `compute_call_cost()`

`compute_cost` is a *briefing* price: the rate card's single token rate (the
digest model's) plus the amortised fixed share and margin. An LLM call that is
not a briefing must not go through it — the Haiku trip paragraph did, and was
billed ~$0.62 a time, 98% of it droplet/subscription share and margin, for a
call that costs a fraction of a cent. Such calls use `compute_call_cost`:
tokens only, at the model's own list rate from `MODEL_TOKEN_RATES_PER_1K`
(an unpriced model raises, like an unpriced cache TTL), with the model and
token counts in the ledger row's `metadata`.

#### The ledger is not the true cost — `usage_footprint()`

`cost_ledger.cost` is what was *charged*, not what the usage cost to run.
`compute_cost` amortizes fixed cost over `max(estimated_monthly_briefings, 500)`
and then adds margin, so the billed fixed share is whatever the rate card
guessed the monthly volume would be. Prod ran 1632 briefings/month against an
estimate of 500 until 2026-08-31: every row before that carries a $0.50 fixed
share against a true $0.153, a **2.94x over-recovery** of which the 10% margin
is the small part. De-margining does not fix it. Worse, the estimate was bumped
to 1600 (cost_config v4), so a pilot's lifetime sum now blends two amortization
bases and is not comparable between pilots.

`impact.usage_footprint()` (pure) recomputes from the real basis:

```python
true_cost = own_variable_usd + (fixed_monthly / briefings_per_month) * own_briefings
```

`api/credits.user_usage_stats()` is the DB half: one query for the pilot's
briefing rows, then the pure call. A row whose `detail_json` cannot be read
(missing/unparseable/either key absent) counts as **unknown**, never `0.0` — it
keeps its fixed share and is reported in `unknown_variable_rows`, so the total
only ever understates.

**This is what `personal_impact()` and the `/preview` burn rate now consume.**
Before, `coverage_ratio = donation ÷ ledger_cost` told donors they had covered
~3x less of their own usage than they really had, and held the
`covers_others` / `future` bands shut. Note the recomputed figure is amortized
at *current* volume, so a pilot's number falls as the platform grows — the same
direction the `cost_per_user_month_usd`-relative nudge rungs move.

#### Community panel

`impact.yearly_impact()` → `YearlyImpact`; phrasing flips at full coverage:

- below 1.0 → "this year's donations have offset ~{coverage_ratio*100:.0f}% of
  the running costs so far."
- `coverage_ratio ≥ 1.0` → "this year's costs are fully covered" (+ "plus ~N
  months ahead" when `surplus_months = months_covered − months_elapsed ≥ 1`).

#### Adaptive translation ladder (prospective "donate €X" preview)

`impact.choose_translation()` adapts the *translation type* (not just the unit)
so the chosen number lands ~2–24 and never reads "0"/"0.3". `GET
/api/donations/preview?amount=&currency=` serializes it; logged-in pilots with
history get the personal path (small amounts vs their own burn rate), everyone
else the program average.

| Amount (USD, rough) | Preferred translation (`kind`) | Source |
|---|---|---|
| small (≤25) | "covers ~N months of **your own** usage" (`personal_months`, logged-in w/ history); else "covers one pilot for ~N months" (`user_months`); else "funds ~N briefings" (`briefings`) | burn rate / `cost_per_user_month` / `cost_per_briefing` |
| medium (≤150) | "covers ~N pilots for a month" (`users_for_month`) or "funds ~N briefings" (`briefings`) | `cost_per_user_month` / `cost_per_briefing` |
| large (>150) | "covers ~N months of running the whole service" (`service_months`) | `monthly_run_cost_usd` |

#### Stats trio (transparency header on the donate page)

`GET /api/donations/summary` carries a `stats` block + a `run_cost` block:

- **active_pilots_30d** — `num_users` from the 30d cost report.
- **briefings_all_time** / **briefings_last_30d** — `COUNT(*)` over
  `briefing_usage` (all rows, and rows inside the same 30d window as the pilots
  figure). **Not** `briefing_packs`: a pack row is deleted by T2 retention and
  cascades away with its flight, so a pack count understates history and can
  shrink over time even though the briefing really was generated and really did
  cost tokens + CPU. Counting `briefing_usage` — never purged — also makes this
  agree exactly with the admin Usage tab, which aggregates the same table.
- **analysis_words_all_time** — `SUM(briefing_usage.llm_output_tokens) × 0.75`.
  **Output tokens only** (what the AI *wrote*, not input/total). `words_to_books`
  (~90,000 words/novel) is an optional, clearly-approximate flourish; words is
  the headline.
- **run_cost** — `monthly_run_cost_usd` + `cost_per_user_month_usd`, rendered in
  the viewer's currency. Publishing active pilots + run cost lets a reader back
  out per-pilot cost — **intended** (transparency), not a leak. (A standalone
  public cost-breakdown page/link is deferred; the donate page itself is the
  public transparency surface for now.)

Frozen dataclasses (`ProgramEconomics`, `DonationImpact`, `YearlyImpact`,
`PersonalImpact`, `TranslationChoice`) hold the raw numbers; phrasing lives in a
thin formatter (i18n-friendly). Every path returns a neutral empty state when
there are no donations or `active_users == 0`.

### API endpoints (as built — all live under `/api/donations`)

| Endpoint | Method | Auth | Purpose |
|----------|--------|------|---------|
| `/api/donations/checkout` | POST | User or anon | Create a Stripe Checkout Session (`{amount, currency, recurring}`) → returns redirect URL |
| `/api/donations/webhook` | POST | Stripe sig | **Source of truth**: record/refund on `checkout.session.completed`, `charge.updated`, `charge.refunded`, `invoice.payment_succeeded` (subscription renewals; the first invoice is skipped — Checkout already recorded it); verifies `STRIPE_WEBHOOK_SECRET`; idempotent on `provider_ref` |
| `/api/donations/email-receipt` | POST | None (opt-in) | Send a one-off confirmation email for a just-completed donation; reads the Checkout `session_id` straight from Stripe (avoids racing the webhook); recipient derived from the donation (account email, else Checkout email) so a forged `session_id` can't spam an inbox |
| `/api/donations/me` | GET | User | Viewer's donation total + program-average `impact` + retrospective `personal` panel (lifetime cost, "+N pilots"/forward overflow) + `usage` footprint — what their own briefings really cost, shown to donors *and* never-donors (USD + `fx`) |
| `/api/donations/summary` | GET | None | Public: this-year community coverage + `stats` trio (active pilots 30d, briefings all-time, AI words) + trailing-365d pilots/briefings pair + `run_cost` block |
| `/api/donations/nudge` | GET | User | **Web-only.** Should the briefing page offer a donate chip right now: `{show, kind, rung, reason, summary}` |
| `/api/donations/nudge/ack` | POST | User | **Web-only.** `{action: shown\|clicked\|dismissed}` against the open ask |
| `/api/donations/preview` | GET | User or anon | Adaptive-ladder translation of a prospective `?amount=&currency=` (personal path when logged-in w/ history, else program average). `amount` outside checkout's `_MIN_AMOUNT`..`_MAX_AMOUNT` (1..100000, NaN/inf included) is a 422 (#1064) |

### Stripe flow

1. Donor picks amount + currency (defaults to their display currency) on the web donate page.
2. Server creates a **Checkout Session** (hosted page → minimal PCI scope; supports cards,
   Apple/Google Pay, SEPA, iDEAL). `mode=payment` for one-time, `mode=subscription` for recurring.
3. Donor pays on Stripe; redirected back to a thank-you page.
4. **Webhook** confirms and writes the `donation_ledger` row (never trust the client redirect).
   Idempotent on `provider_ref`/event id against Stripe's retries.
5. `charge.refunded` flips `status` and removes the contribution from aggregation.

### VAT & legal

- **Pure, unconditional donation = outside the scope of VAT** (EU) and not a taxable sale
  (US): no goods/services in return. This must stay true — *any* perk turns it into a
  digital-services supply and triggers EU **OSS** VAT at the donor's local rate. Keep
  donations perk-free.
- Operator is **merchant of record** (Stripe is the processor, not the seller of record).
  Donations received may be **income** depending on the operator's legal structure — an
  income-tax matter, separate from VAT.
- **iOS App Store:** keep the donate flow **web-only**; do not surface a donate button
  inside the app binary. Apple requires donations from non-registered-nonprofits to go
  through IAP (30% cut) otherwise. Web-only sidesteps this.

### Key choices

- **Separate `donation_ledger`, not `cost_ledger`**: money-in with currency/refund/Stripe-ref
  is a different shape from positive-USD money-out; keeps the cost ledger's "always positive
  = cost" invariant intact.
- **In flyfun-common**: payments are cross-app like the cost ledger; weather only adds the
  impact framing.
- **USD canonical, display-only conversion**: avoids FX drift in stored totals, one source of truth.
- **Webhook is source of truth**: never record from the client redirect.
- **Impact over amount**: show coverage ("1 user for ~8 months"), never "you gave $X";
  margin excluded from the run-cost used for impact.
- **Anonymous donations allowed**: `user_id` nullable; attribute when logged in.

### Open questions

- Recurring donations: Stripe Billing subscription vs. recurring Checkout — and how to
  show/cancel an active recurring pledge.
- Whether to surface a logged-in donor's own running impact in the iOS app (read-only, no
  donate button) once `/api/donations/me` exists.
- `active_users` denominator: 30d distinct vs. a rolling 90d average — affects how volatile
  the "covers N users" number looks month to month.
- Fee transparency: show gross vs. `net_usd` (after Stripe fee) in the community total.

## Key Choices

- **Pure computation module** (`costs.py`): frozen dataclasses, no DB imports, fully testable. The API layer handles DB/ORM.
- **Shared cost_ledger**: All flyfun apps write to the same table via `flyfun_common.costs.record_cost()`. Cross-app cost visibility without a separate hub service.
- **USD everywhere**: No credits abstraction. Cost is always positive USD. Simpler, honest.
- **No balance displayed**: The service is free — showing a spend balance is misleading. Donations are surfaced as *impact* (coverage), never a balance — see [Donations (Stripe)](#donations-stripe).
- **spending_limit retired**: the old per-user `UserRow.spending_limit` spend balance (decrement + $5 auto-reload) is gone — column dropped in flyfun-common, churn removed from `charge_briefing()`. Donations live in `donation_ledger` — see [`spending_limit` retired](#what-spending_limit-was--now-retired).
- **Failure-safe charging**: `_charge_briefing_cost()` catches all exceptions. Broken cost system never blocks a briefing.
- **Versioned configs**: Admin updates create a new row. Old configs remain for auditing.
- **Program report ≠ amortized per-briefing**: For operator-facing reporting, fixed cost is the *real* rate-card amount prorated to the window, and variable is the *actual* token+storage from the ledger — not the `est`-amortized share each briefing was charged. The two intentionally diverge at low volume.
- **Itemized subscriptions**: `subscription_details` is the source of truth in the editor; `subscriptions_monthly_usd` is recomputed as its sum on PUT so the rate card never drifts from its line items.

## Gotchas

- `charge_briefing()` no longer touches the user row at all (no `with_for_update`, no balance) — it only appends a ledger row. Don't reintroduce a per-user balance read here.
- The transparency endpoint is public (no auth) — intentionally exposes the cost structure.
- Historical `description` fields may still contain "credits" text from before the migration.
- `detail_json` holds the full CostBreakdown; `metadata_json` is for lightweight context. Don't mix them.
- Adding a `CostBreakdown` field is migration-free but only reaches *new* rows. Readers must treat a missing key as unknown, never as `0.0` — see `cache_saving_usd` above.
- Never hardcode a prompt-cache TTL. It lives in `costs.DIGEST_CACHE_TTL`, and the rate card's write multiplier is derived from it.
- `reference_id` stores `briefing_usage_id` as a string for **briefing** rows only — admin queries cast it to int for the JOIN, so the join is gated on `category == "briefing"`. Other categories carry a flight or trip id, and SQLite/MySQL casts keep leading digits (`"7zz-…"` → 7), which once attached a different briefing's flight to a highlight row.
- The program report sums variable cost by parsing each briefing's `detail_json` in Python (dialect-agnostic) rather than SQL JSON extraction; bounded by briefings-per-window so it's cheap.
- The admin cost table (`build_cost_table_report` → pure `prorate_fixed` + `build_cost_table`) prorates fixed cost **per rate-card version**; both ledger readers parse briefing rows through `briefing_ledger_figures`, which reads a malformed or null detail as zero instead of failing the report over the part of each window it was active, unlike `build_program_report`, which prices the whole window at the active card. The donation economics keep using the latter. `cost_ledger` has no `created_at` index (~17.5k rows, 6.5 MB on prod, 2026-10), so the table reads the 365d window once and buckets in Python; add `(service, category, created_at)` in flyfun-common if it ever grows large.
- `/api/admin/cost-report` returns `null` (not 404) when no active config exists — the frontend renders an empty state.

## References

- Pure cost computation: `src/weatherbrief/costs.py` (`compute_cost`, `compute_program_cost`)
- Cost API, admin config & program report: `src/weatherbrief/api/credits.py`
- DB models: `src/weatherbrief/db/models.py` (CostConfigRow)
- Shared ledger model: `flyfun_common.db.models.CostLedgerRow`
- Shared ledger utilities: `flyfun_common.costs.record_cost()`
- Charging hook: `src/weatherbrief/api/packs.py` → `_charge_briefing_cost()`
- Admin Cost tab: `web/ts/admin-cost-view.ts`, `web/admin.html`
- Program cost-summary page: `web/cost-summary.html`, `web/ts/cost-summary-main.ts`
- Tests: `tests/test_costs.py`, `tests/test_cost_report_api.py`
