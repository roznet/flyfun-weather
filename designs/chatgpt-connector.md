# ChatGPT connector (Custom GPT + OpenAPI Action)

> Native ChatGPT support as the sibling of the Claude MCP connector — same eight
> capabilities, one shared core, two front-doors.

## Why two front-doors

The Claude integration is an **MCP server** (`weatherbrief.mcp.server`, deployed at
`mcp.flyfun.aero/weather`, OAuth 2.1 + DCR). ChatGPT's cleanest path for a
shareable, end-user-facing integration is a **Custom GPT** with an **OpenAPI
Action**: ChatGPT calls a small REST surface directly (server-to-server) and the
builder is configured with a pre-registered OAuth client.

Rather than re-implement the meteorology (all of which is upstream in the
analysis pipeline and served as raw JSON by the REST API), both front-doors are
thin and **share their response shaping + meteorological guardrails**, so Claude
and ChatGPT cannot drift.

```
              ┌──────────────────────────┐
  Claude  ──▶ │ weatherbrief.mcp.server  │ ─┐
   (MCP)      └──────────────────────────┘  │   shared shaping + guardrails
                                            ├─▶ weatherbrief.connectors.views
              ┌──────────────────────────┐  │    (summarize_advisories,
  ChatGPT ──▶ │ weatherbrief.api.agent   │ ─┘     convective_detail, advisory_detail,
 (OpenAPI)    └──────────────────────────┘         summarize_altitude_table,
                                                   summarize_alternates,
              both reuse upstream logic            briefing_freshness_status, …)
              (analysis pipeline, REST handlers)
```

## Modules

- **`weatherbrief/connectors/views.py`** `[project]` — pure `dict → dict` shapers,
  the only logic shared between the two connectors. Carries the guardrails, each
  a module-level `*_NOTE` constant injected into the payload the model sees:
  - `CROSS_CHECK_NOTE` — cross-check is *context, not a downgrade signal* (#178).
  - `CONVECTIVE_NOTE` — provenance: `el_top_ft` is parcel-derived, NOT the
    model's convective cloud field, so high CAPE with `max_cover_pct ~0` is the
    expected pattern, not a contradiction.
  - `MITIGATION_NOTE` — advice only; reports the *sub-issue's* status if applied
    (`mitigated_status`), never a grade downgrade (#330).
  - `ALTERNATES_NOTE` — these are WEATHER-improvement divert candidates, not
    legally filed operational alternates; the EASA/FAA "alternate required?"
    trigger is advisory and no operational suitability (hours, PPR, fuel, NOTAM)
    is evaluated.
  - `ASSESSMENT_UNAVAILABLE_NOTE` (via `assessment_note()`) — UNAVAILABLE is the
    *absence* of an assessment, not a mild GREEN; never narrate it as reassuring.

  Advisory mitigations mirror `cross_check`'s two-layer exposure: a neutral
  `aggregate_mitigations_present` hook always, full objects only in the
  non-green/flagged window. `alternates_hook` is the same idea for alternates.
  Key exports: `summarize_advisories`, `summarize_altitude_table`,
  `advisory_detail`, `convective_detail`, `summarize_alternates`,
  `alternates_hook`, `briefing_freshness_status`, `assessment_note`, `nwp_block`,
  and the five note constants above.

- **`weatherbrief/api/agent.py`** `[project]` — the ChatGPT front-door router,
  mounted at `/agent/v1`. **In-process reuse, no localhost loopback:**
  - *Read* endpoints reuse the same helpers the main REST handlers use
    (`_get_pack_dir`, `list_packs`, `gated_data_status`) and read the pack JSON
    artifacts directly, then apply the shared shapers.
  - *Write* endpoints (`createFlight`, `refreshBriefing`) call the existing
    route handlers directly — reusing all the throttling / gating /
    background-task machinery with zero duplication.
  - **Whenever a route handler is called out of band, pass every
    `Depends()`/`Query()`-defaulted param explicitly.** Outside FastAPI's request
    handling the omitted param binds to the `fastapi.params.*` sentinel object,
    which is truthy — `listFlights` calling `list_all_flights` would hand a
    `Query` sentinel to `past_q` and blow up on `.split()`. Same footgun as
    CLAUDE.md's `Depends()` note; regression-tested by
    `test_list_flights_does_not_leak_query_sentinels`. (Plain-valued defaults
    like `refresh_briefing`'s `source="user"` are safe to omit.)

- **`weatherbrief/api/app.py`** — registers `agent_router` (own `/agent/v1`
  prefix, not `/api`) and serves an **isolated OpenAPI** at
  `/agent/v1/openapi.json`: only the eight operations + the OAuth2
  authorization-code security scheme. That tiny document is the artifact pasted
  into the Custom GPT builder, decoupled from the app's large internal API.

## Endpoint ↔ MCP tool parity

| OpenAPI operation (`operation_id`) | Method + path | MCP tool |
|---|---|---|
| `listFlights` | `GET /agent/v1/flights` | `list_flights` |
| `createFlight` | `POST /agent/v1/flights` | `create_flight` |
| `getBriefing` | `GET /agent/v1/flights/{id}/briefing` | `get_briefing` |
| `refreshBriefing` | `POST /agent/v1/flights/{id}/briefing/refresh` | `refresh_briefing` |
| `getAdvisoryDetail` | `GET /agent/v1/flights/{id}/advisories/{advisory_id}` | `get_advisory_detail` |
| `getDigestContext` | `GET /agent/v1/flights/{id}/digest-context` | `get_digest_context` |
| `getAlternates` | `GET /agent/v1/flights/{id}/alternates` | `get_alternates` |
| `getAirportWeather` | `GET /agent/v1/airport-weather` | `get_airport_weather` |
| `getAreaOutlook` | `GET /agent/v1/area-outlook` | `area_outlook` (#836, see `area-outlook.md`) |

**Route input (#745, #749).** Both `createFlight` and MCP `create_flight` take a
single `route` string (filed Field-15 or a plain waypoint list, airports included,
≤2000 chars), not a `waypoints` list: one input so the calling LLM never has to
choose between two, or strip airways/SIDs/speed groups itself. Each interprets it
first (MCP over HTTP via `/api/flights/interpret-route`; `createFlight` by calling
the `interpret_route` handler in-process), creates the flight with the
`interpreted` waypoints plus `raw_route` (as the web Save flow does), and returns
`route` = `interpreted`/`skipped`/`off_route` plus a top-level `warning` when
anything was dropped, so the agent relays it to the pilot. Fewer than two resolved
points → error with the `route` summary, nothing created (MCP: an error result;
`createFlight`: HTTP 422 with `detail.error` + `detail.route`). Changing
`CreateFlightInput` changes the pasted contract: the GPT Action must be
**re-imported** in the builder (the schema itself is served live, nothing to
regenerate). Both also take the optional `description` and, for a flight saved
beyond the forecast horizon, skip the refresh and return `briefing.status` =
`pending_coverage` with `available_date` / `full_briefing_date`. `createFlight`
runs the sync `interpret_route` / `create_flight` handlers via
`asyncio.to_thread` so the route resolution doesn't block the event loop.

**No duplicate flights, no forced re-runs (#1103).** Both connectors create with
`reuse_existing=True` on `CreateFlightRequest`: when the pilot already has a
future flight on the same waypoints and cruise altitude departing within 15 min
(`REUSE_DEPARTURE_TOLERANCE`; duration, ceiling and description not compared),
`POST /api/flights` returns that flight with `reused: true` instead of creating
one, and the connector adds `reused` plus a `note` and still calls refresh, which
the gate usually answers `already_fresh` at no cost. The apps never set the flag.
A refresh answering `already_fresh` / `realtime` gets
`views.ALREADY_FRESH_NEXT_STEP` appended to the gate's reason ("call get_briefing,
do not create a new flight to force a refresh"): before it, an assistant told only
"1 of 2 models updated" re-created the same trip 8 times. The `briefing` block of
both creates comes from `views.auto_refresh_status`, which also reports a leg
queued behind the pilot's other refresh (`waiting_for_own`, ~4 min). Output-only
changes: no GPT Action re-import needed.

The operation **descriptions** (docstrings) mirror the MCP tool docstrings,
including the "drill in before answering / cross-check is not a downgrade signal"
guidance, so the GPT behaves like the Claude connector. The same guardrails are
repeated in the isolated schema's top-level `description` (built in `app.py`),
which is where the "alternates are weather-improvement candidates, not
operational alternates" warning also lives — a GPT reads that description even
when it doesn't call the operation.

> Flight-day `live` block (#641): both `getBriefing` and MCP `get_briefing`
> carry `live` — newest METAR/route SIGMETs + significant changes since the
> briefing, null when there is none — from the one helper
> `tasks/live_layer.py::live_summary` (in-process here; the MCP server reads
> `GET /api/flights/{id}/live/summary`). Its `note` and the MCP server
> instructions / OpenAPI top-level description say: lead with alert-tier
> changes, the digest predates them, live never re-grades. Details in
> [live-observation-layer.md](live-observation-layer.md).

> Note: `getBriefing` reads the **cached** `altitude_table.json` (the cheap GET
> path persisted at refresh, #259) rather than recomputing the sweep; it is
> omitted for packs that predate that artifact.

## Authentication

Reuses the existing OAuth stack (`flyfun_common.oauth`) and the broad **`mcp`
scope** — no new scope, same consent screen as the Claude connector. Endpoints
under `/agent/v1` are not in any `register_scope_paths` allowlist, so `mcp`-scoped
(and unscoped) tokens reach them; a `flights:read`-only token does not.

Unlike the MCP connector (which uses Dynamic Client Registration), **Custom GPT
Actions require a pre-registered confidential client** (you type `client_id` +
`client_secret` into the builder). The AS already supports this — provision the
client through the existing **DCR endpoint** so the secret is hashed the way the
token endpoint verifies it:

> **Requires `flyfun-common >= 0.6.1` (PKCE optional)** — `pyproject.toml`
> currently pins `>=0.6.2`, so the floor is already satisfied. The Claude/MCP flow is
> OAuth 2.1 + PKCE; the AS originally *required* `code_challenge`. ChatGPT GPT
> Actions are confidential clients that authenticate with `client_secret` and
> **do not send PKCE**, so they 422'd at `/oauth/authorize`. `0.6.1` makes PKCE
> optional-when-absent / enforced-when-present (safe because the token endpoint
> always requires a valid `client_secret`). This connector depends on it.

OAuth endpoints (from `deploy/weather.flyfun.aero.caddy`):
- authorize: `https://weather.flyfun.aero/oauth/authorize`
- token: `https://weather.flyfun.aero/oauth/token` (`client_secret_post`)
- register (DCR): `https://weather.flyfun.aero/oauth/register`

### Setup steps

1. In ChatGPT (Pro/Team/Enterprise/Edu) **create the Custom GPT**, add an
   **Action**, and import the schema from `https://weather.flyfun.aero/agent/v1/openapi.json`.
2. Set Authentication = **OAuth**, scope `mcp`, token exchange = **POST**.
   Authorization URL / Token URL as above. The Client ID/Secret fields won't let
   you save empty — enter a placeholder (`temp`) for now. Save the GPT — ChatGPT
   now shows its **callback URL**, e.g.
   `https://chat.openai.com/aip/g-<gpt-id>/oauth/callback`.
3. **Provision the client** with that callback as the redirect URI. Register
   **both** the `chat.openai.com` and `chatgpt.com` variants — ChatGPT uses either:
   ```bash
   curl -sX POST https://weather.flyfun.aero/oauth/register \
     -H 'Content-Type: application/json' \
     -d '{"client_name":"FlyFun Weather GPT",
          "redirect_uris":["https://chat.openai.com/aip/g-<gpt-id>/oauth/callback",
                           "https://chatgpt.com/aip/g-<gpt-id>/oauth/callback"]}'
   ```
   The response returns `client_id` + `client_secret` (shown once).
4. Paste the real `client_id` + `client_secret` over the placeholders, Save.
5. Open the GPT, run a tool → complete the FlyFun login + `mcp` consent → tools work.

The GPT's **Instructions / Description / conversation starters** to paste into the
builder live in [`chatgpt-connector-gpt-config.md`](chatgpt-connector-gpt-config.md).

**No CORS change is required**: Actions are called server-to-server by OpenAI, not
from a browser (unlike the Claude MCP connector, whose browser handshake needs the
scoped `claude.ai`/`claude.com` CORS allowlist).

### Operational gotchas (learned the hard way)

- **The GPT id (`g-…`) changes when you save/re-save the GPT.** A callback copied
  from a draft won't match the id ChatGPT actually sends, giving
  `400 {"detail":"redirect_uri not registered"}`. There is **no DCR *update*
  endpoint**, so read the real `redirect_uri` from the server log
  (`docker logs weatherbrief | grep /oauth/authorize`) and update the client's
  `oauth_clients.redirect_uris_json` directly (a parameterized SQL `UPDATE` on the
  prod MySQL keyed by `client_id`). The `client_id`/`secret` stay the same, so the
  builder needs no change.
- **Operation descriptions must be ≤300 chars** or the Action validator flags them
  and silently truncates the overflow — which once cut the load-bearing
  `getAdvisoryDetail` guardrail. Kept in check by the trimmed docstrings in `agent.py`.
- **"object schema missing properties" warnings are harmless** — the endpoints
  return free-form `dict` (`type: object`, no declared fields). Actions still
  import and run; it's cosmetic, not a blocker.

## Testing

- `tests/test_connectors_views.py` — the shared shapers (pure; runnable without
  the heavy deps).
- The MCP suite (`tests/test_mcp_advisory_detail.py`) still exercises the same
  shapers via `weatherbrief.mcp.server` aliases — proof the two front-doors share
  one implementation.
- `tests/test_agent_endpoints.py` — `TestClient` smoke tests for the part unique
  to `api.agent`: the in-process route wiring the shaper/MCP suites don't reach.
  Covers `getBriefing` (happy path, `none` envelope, alternates hook present),
  `getAlternates` (happy path + `none` when not computed), `createFlight` (route
  string → interpreted waypoints + `raw_route`, dropped points in `route` and
  `warning`, unresolvable route → 422 with nothing created, bad departure time →
  422 not 500, `description` stored, beyond-horizon → `pending_coverage` with no
  refresh), `listFlights` (all
  sections, and the Query-sentinel regression), the ownership gate (a private
  flight owned by another user 404s on `getBriefing` / `getDigestContext` /
  `getAlternates`), the flight-day `live` block (null without a layer, equal
  to `/api/.../live/summary` with one), the ≤300-char operation-description
  limit, the advisory-not-found 404 (not a 500 when an advisory dict
  has no `advisory_id`), and that `getAdvisoryDetail` actually injects the
  cross-check guardrail text. Several of these were verified to fail against the
  pre-fix code — keep them when refactoring the router.
