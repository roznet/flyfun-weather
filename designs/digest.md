# Digest Layer

> Output generation: plain-text digest, Skew-T plots, and LLM-powered weather briefing

All modules in `src/weatherbrief/digest/`.

## Intent

Transform analysis results into actionable outputs. Three output types exist: plain-text (always), Skew-T plots (optional), and LLM digest (optional). Each is independent and failure-tolerant.

## Plain-Text Digest (`digest/text.py`)

Always generated. Formats `ForecastSnapshot` into console-readable text.

```python
text = format_digest(snapshot, target_time, output_paths=["data/..."])
```

Sections: header (route/date/alt), per-waypoint forecasts + analysis, METAR/TAF observations and route SIGMETs (D-0 only), weather alternates (when present), model agreement summary, output files footer. Handles missing data gracefully throughout.

**Sounding analysis formatting** — for each waypoint with sounding data:
- Thermodynamic indices: freezing level, CAPE, LCL, K-index, total totals, precipitable water, lifted index, bulk shear
- Convective risk banner with severe modifiers
- Icing zones with type (RIME/MIXED/CLEAR), SLD flag, and altitude range
- Cloud layers with coverage category (SCT/BKN/OVC)
- Band comparisons: per-band worst-case icing/cloud across models with agreement indicators

## Skew-T Plots (`digest/skewt.py`)

MetPy-based Skew-T log-P diagrams per waypoint/model combination, plus a
*separate* companion hodograph PNG (the hodograph is its own plot now, not a
Skew-T inset).

```python
paths = generate_all_skewts(snapshot, target_time, output_dir)  # also emits companion hodographs
```

**Skew-T plot** (`generate_skewt`): temperature/dewpoint/wind barbs, parcel profile with LCL/LFC/EL markers, CAPE/CIN shading, altitude labels + cruise line. Analysis overlays (`_draw_cloud_layers` / `_draw_icing_zones` / `_draw_inversion_layers`) come from the sounding analysis; a generic 0 to -20°C icing band is the fallback when there are no analysis zones.

**Companion hodograph** (`generate_hodograph`, via `_draw_hodograph_on_axes`): altitude-colored wind trace; requires wind data.

- PNG at 150 DPI; Skew-T figsize `(9, 5)`, hodograph `(6, 6)`
- Requires >= 3 pressure levels with temperature; dewpoint and wind optional
- Uses `matplotlib.use("agg")` — required for worker thread compatibility (macOS backend crashes on non-main threads)

## LLM Digest

Three-file architecture following a config-driven pattern:

### Config (`digest/llm_config.py`)

```python
config = load_digest_config("default")  # or "openai", or from env
llm = create_llm(config)  # → BaseChatModel via init_chat_model
prompt = config.load_prompt("briefer", locale="fr", guidance_key="balanced")  # → markdown string
```

- JSON configs in `configs/weather_digest/{name}.json`
- Resolution: explicit name → `WEATHERBRIEF_DIGEST_CONFIG` env → `"default"`
- `create_llm()` uses LangChain `init_chat_model(model, model_provider, **knobs)` — no custom provider logic. `LLMConfig`'s optional knobs (`temperature`, `thinking`, `effort`, `max_tokens`) are passed **only when set**, so a config that omits them sends exactly the request it always did; `temperature: null` omits it (the 5.x models 400 on any non-default sampling value). `with_structured(llm, schema, llm_config)` applies the config's `structured_output` method — `function_calling` (forced tool call, the LangChain default) or `json_schema` (native `output_config.format`); Sonnet/Opus 5.5 400 on a forced tool call, so they need `json_schema`. Every structured LLM call goes through it — the briefer, the trip paragraph, `run_digest_eval.py` and `run_longrange_eval.py` — so a config moved to a 5.x model never hits the forced-tool-call 400. `effort` and `structured_output` are `Literal`s, so a typo fails at config load.
- **Briefer model (#717, 2026-10-09):** `default.json` runs `claude-sonnet-5-5`, adaptive thinking at `effort: low`, `json_schema`, `max_tokens: 16000` (LangChain's fallback for a model its profile table doesn't know is 4096, too tight with thinking sharing the budget), prompt `briefer_v6` (v5 plus the equipage rules of #827, below; v5 was v4 plus the minority-view wording rule). Both `briefer_v6` and `v7` carry the #1154 rule (meteorology-decisions §109): an icing zone printed `severe-possible` (SFIP SEVERE, `prompt_builder._icing_risk_label`) is graded like moderate by the Icing card and never turns the briefing RED on its own. `briefer_v7` (#1105, not yet the default: needs an `/eval-digest` run) is v6 with §44's observed-worse rule bounded by the observation's age, and explains the timed comparison lines and TAF trends (meteorology-decisions §103). `sonnet46.json` keeps the previous production setup (Sonnet 4.6, T=0, `briefer_v3`, function calling) for rollback and as the A/B baseline. Thinking-off (`between_tools`) was evaluated and rejected. Eval record: issue #717 and `meteorology-decisions.md` §44.
- **Reviewing prod digests:** the `prod-briefings-review` skill (part C) runs mechanical checks on every digest in a window, ranks a sample (fixed-rule picks, diversity, lone carriers; `--n` is a ceiling) and reviews it against the stored `digest_context.txt`, appending findings by weakness number to `$DATA_DIR/reviews/digest_reviews.jsonl` so a prompt change can be judged over days.
- `load_prompt()` injects locale content (from `prompts/locales/{locale}.md` frontmatter + body, replacing `{locale}` and vocabulary tokens) and the `{guidance}` placeholder (from `digest_guidance/{key}.md`). `load_prompt_parts()` is the cache-aware variant: it splits the rendered prompt at `{guidance}` into `(head, tail)` — byte-identical to `load_prompt()` when concatenated — so the breakpoint can sit on the head. `render_prompt()` renders text a caller already holds (eval `--prompt` override)
- `DigestConfig` also carries separate `longrange`, `translator` and `trip` LLMConfigs, used by the long-range regime, DWD translation and the trip paragraph respectively. `longrange` defaults to `claude-haiku-4-5-20251001` with no temperature (kept on 4.5 after the 2026-10-09 A/B: 5.5 read SETTLED as MIXED on 5/8 routes; it sent `temperature=0.0` until 2026-10-31, which the anthropic SDK 2.x API rejects — every long-range digest 400'd from 2026-10-28). `LLMConfig.temperature` defaults to `None`; only `openai.json` sets one; `translator` is `claude-haiku-5-5` (thinking off, effort low; 2026-10-14 blind A/B, see *DWD Synoptic Overview Side-Output*); `trip` is `claude-haiku-5-5` (thinking off, effort low, `json_schema`) — see `designs/flight-trips.md`.

### Context Assembly (`digest/prompt_builder.py`)

```python
context = build_digest_context(
    snapshot, target_time,
    text_forecasts=text_fcsts,      # optional TextForecasts (NWS or DWD)
    previous_digest=prev_digest,    # optional, for trend
    route_advisories=manifest,      # optional RouteAdvisoriesManifest
    altitude_table=table,           # optional AltitudeTableResult → OPTIONS TO IMPROVE (Altitude)
    confidence_note=note,           # optional long-range FORECAST CONFIDENCE note
    flight_rules="vfr_only",        # → pilot-capability line
    units_region="europe",          # visibility unit formatting
    dwd_translated=blocks,          # optional list[(DWDDayBlock, english)]
    dwd_is_synoptic_extract=False,  # framing for non-German routes
    longrange=False,                # True → coarse quant + drop raw text forecasts
)
```

Builds structured text. Sections are appended only when their data is present:
1. Header: `ROUTE / DATE (with day-of-week) / BRIEFING ISSUED / ALTITUDE / PILOT CAPABILITY / AIRCRAFT`. `AIRCRAFT` (#827) comes from `RouteAdvisoriesManifest.aircraft`, the equipage the icing card was graded for: `FIKI, ceiling N ft` / `not FIKI` / `FIKI not set (icing graded as not FIKI)`; absent on pre-#827 packs so their replayed context is unchanged
2. `=== FORECAST CONFIDENCE ===` — long-range only: the code-computed `confidence_note` (when the high-res GRIB first covers this flight). See *Long-Range Outlook* below.
3. `=== OPTIONS TO IMPROVE (advice only — do NOT change the assessment) ===` — deterministic, consolidated block (`_format_options_to_improve_context`, #330). Two sub-parts: an **Altitude** sub-block (`_format_altitude_options_context`) that states the planned-altitude advisory picture and what the best-below / best-above-cruise alternatives improve/worsen via the shared `diff_altitude_rows` primitive — it OWNS the altitude axis because only it shows the cross-advisory trade-off; and an optional **Tactical** sub-block (`_format_tactical_mitigations_context`) listing each advisory's non-altitude `aggregate_mitigations` (ROUTE_POSITION/TIMING, `kind != ALTITUDE`) by advisory name. Per-advisory ALTITUDE mitigations are dropped from the digest (they'd double-narrate the altitude block and hide its worsens-Y trade-off; they stay on UI/MCP). A third sub-part (#827, `_format_icing_escape_context`) lists the `aircraft_icing` card's `addresses="icing_escape"` mitigation as "Icing escape (contingency if iced, not a planned altitude)": it is where an iced aircraft goes, not a cruise level to plan, so the altitude block does not own it and dropping it (as the ALTITUDE filter did) left the briefer blind to it. The Tactical sub-part is omitted when no advisory has a non-altitude mitigation, and the whole section is omitted when both sub-parts are empty. The LLM only *phrases* the structure — it never invents the numbers and these are advice only (a RED advisory with a mitigation is still RED). See [advisories.md](./advisories.md) for the table and the `Mitigation` model.
4. `=== QUANTITATIVE DATA ===` — per-waypoint surface, weather, cruise-level, wind components, then the per-waypoint sounding analysis (`_format_sounding_context`: thermo indices, icing zones type/SLD/risk, cloud layers, convective risk). The waypoint soundings are first resolved with the engine methods the advisories graded on (`RouteAdvisoriesManifest.engine_methods` → `advise.resolve_waypoint_analyses`, #1013), so the icing zones printed are the ones the card graded; old manifests without the record keep the stored Ogimet-DD zones. "Cloud" lines are dropped when the graded cloud layers are the NWP envelope already printed as "NWP cloud" and model divergence (`_format_divergence_context`: only moderate/poor agreement, "variable level(spread=...)") inline. There is no separate model-comparison or altitude-band-comparison section. **Long-range** replaces this with a coarser `_build_coarse_quant` block and drops the raw text-forecast section (NWS AFD / non-covering DWD describe a different day at that range).
5. `=== ROUTE ADVISORIES ===` — deterministic hazard assessments (`_format_route_advisories_context`)
6. `=== METAR/TAF OBSERVATIONS ===` — D-0 only: corridor airports, flight categories, raw METARs, TAF trends
7. `=== SIGMETs ALONG ROUTE ===` — D-0 only, when `route_sigmets.count` > 0
8. `=== TEXT FORECASTS (...) ===` — translated DWD blocks (`_format_dwd_translated_context`, full or synoptic-extract framing) if available, else NWS AFD / raw DWD entries
9. `=== PREVIOUS DIGEST (for trend comparison) ===` — prior assessment/reason/synoptic/trend (if available)

Sections 5–9 are shared by both regimes and appended by `_append_shared_sections`. Two exclusions to know about: the `model_agreement` advisory is filtered out of the advisories and tactical blocks (`_DIGEST_EXCLUDE_IDS` — meta-level, not useful to the LLM), and **weather alternates are deliberately NOT fed to the prompt** (#210) — `_format_alternates_context` exists and is wired into the plain-text digest and the UI, but the call site in `_append_shared_sections` is a commented-out NOTE. Don't "fix" it without reopening that decision.

### LangGraph Pipeline (`digest/llm_digest.py`)

Single-node graph — the heavy data prep happens *outside* the graph so only a
lightweight context string enters the graph state (keeps any LangChain trace
payload ~100 KB instead of ~30 MB; LangSmith tracing is off in prod):

```
START → briefer → END
```

`run_digest()` orchestrates three stages:
- **pre-graph (not traced)**: `_fetch_and_translate_text()` calls `fetch_text_forecasts(route)` (dispatches NWS vs DWD by route, None on failure) and, for European routes, translates DWD day-blocks via `translate_dwd_blocks()` (synoptic-extract mode when the route doesn't cross Germany). Then `build_digest_context()` assembles the context string.
- **graph (traced — lightweight state)**: `briefer_node` calls the LLM with `with_structured_output(schema, include_raw=True)` — `schema`/prompt/model switch by regime (`WeatherDigest` + `briefer` vs `LongRangeDigest` + `briefer_longrange`; see *Long-Range Outlook*) — loading the system prompt via `config.load_prompt(prompt_key, locale=, guidance_key=)`, and captures token usage from the raw `AIMessage`. The invocation runs with a **pre-generated `run_id`** (`config={"run_id": uuid4()}`) so we own the root run id rather than letting LangChain auto-generate-and-discard it. The id is returned as `result["digest_trace_id"]` and persisted on the pack (see below).
- **post-graph (not traced)**: formats markdown; re-attaches `dwd_translated` to the result.

```python
result = run_digest(snapshot, target_time, config,
                    locale=, units_region=, guidance_key=, flight_rules=,
                    route_advisories=, previous_digest=)
result["digest"]            # → WeatherDigest (Pydantic model)
result["digest_text"]       # → formatted markdown string
result["llm_input_tokens"]  # → token usage (or None); INCLUDES cached tokens
result["llm_output_tokens"]
result["llm_cache_read_tokens"]   # → prompt-cache split, subsets of
result["llm_cache_write_tokens"]  #   llm_input_tokens — never add them to it
result["dwd_translated"]    # → translated DWD blocks (attached post-graph)
result["digest_trace_id"]   # → controlled LangChain root run id (str UUID)
result["longrange"]         # → which regime actually ran
result["digest_context"]    # → the exact context string sent to the LLM, so the
                            #   pack can persist a byte-faithful eval fixture (#254)
result["diagnostic"]        # → typed Diagnostic if the LLM call failed, else None
                            #   (see weatherbrief.models.Diagnostic +
                            #    weatherbrief.digest.exceptions.classify_llm_exception)
```

### Digest run id (`digest_trace_id`, issue #244)

The digest's root run id is threaded out and persisted on the pack:

`run_digest` (generates `run_id`) → `run_llm_digest` (`DigestResult.digest_trace_id`)
→ `pipeline.BriefingResult.digest_trace_id` → `_build_pack_meta`
(`BriefingPackMeta.digest_trace_id`) → `BriefingPackRow.digest_trace_id`
(migration `066`, nullable `String(36)`). NULL on the provisional pack row
(digest hasn't run yet) and for legacy packs created before #244.

It used to key a 👍/👎 → LangSmith feedback mirror in `POST /api/feedback`.
That mirror was removed on 2026-11-01 when LangSmith was turned off in prod
(it sent the pilot's free-text comment off-platform). Digest ratings now live only in the
DB `feedback` table. The id is kept so a trace can be correlated if tracing is
ever re-enabled (env-only; needs a `PRIVACY.md` update first).

`briefer_node` gates its failure log level by `diagnostic.level` so retryable
transients (rate-limited / overloaded) log at warning, not error.

### WeatherDigest Model

Structured output with 6 fields (the per-hazard fields were consolidated into
`synoptic`, which now carries winds/cloud/precip/icing inline):

| Field | Type | Content |
|-------|------|---------|
| `assessment` | `GREEN`/`AMBER`/`RED` | Go/no-go traffic light |
| `assessment_reason` | str | One sentence justification |
| `synoptic` | str | Large-scale pattern + the key hazards (winds, cloud/vis, precip, icing) that matter for this flight |
| `specific_concerns` | str | Route-specific: Alpine, foehn, valley fog, Channel crossings |
| `trend` | str | How outlook compares to yesterday |
| `watch_items` | str | What to monitor next 24h |

### Long-Range Outlook (dual horizons)

Beyond the **ECMWF GRIB horizon** (`ecmwf_grib_horizon_days()` — 192h → 8 days since ECMWF order 28831 (2026-12-07; 168h → 7 before), read live from `fetch/freshness/registry.py:max_horizon`, *not* hard-coded) the high-resolution GRIB and ICON soundings no longer reach the flight date; only global models (ECMWF/GFS via Open-Meteo, GEM) remain. `is_long_range(snapshot)` (`snapshot.days_out > horizon`) flips the digest into a **trimmed, cheaper long-range regime**:

- A distinct structured model, `LongRangeDigest`, replaces the GREEN/AMBER/RED verdict with a **soft tendency** — never a go/no-go. Fields: `outlook` (`TRENDING_SETTLED` / `MIXED_SIGNALS` / `TRENDING_UNSETTLED`), `outlook_reason`, `synoptic`, `model_agreement`, `trend`, `watch_items`. At this range confidence is driven by how well the remaining global models *agree*, not any single value — hence the explicit `model_agreement` field instead of an assessment.
- A cheaper model + a different prompt: `briefer_node` picks `create_llm(config, longrange=…)` and the `briefer_longrange` prompt (`configs/weather_digest/prompts/briefer_longrange_v1.md`).
- `build_confidence_note()` is **code-computed, not asked of the LLM** (which is unreliable at date arithmetic): it derives from the registry the date the first full-horizon ECMWF GRIB run will cover the flight and phrases the `=== FORECAST CONFIDENCE ===` block ("high-resolution guidance first covers this flight from <date>").
- `run_digest(..., longrange=None)` auto-detects via `is_long_range`; pass an explicit bool to force a regime (used by `scripts/run_longrange_eval.py`).
- Output: `format_longrange_markdown()` renders the outlook icon/label (see below) instead of the traffic-light icon.

**Canonical outlook labels live in `digest/outlook.py`** (a deliberately import-light module: `OUTLOOK_LABELS` plain-text + `OUTLOOK_ICONS` emoji) so `notify/email.py` can render the same strings without importing the LangGraph-laden `llm_digest`. The web UI keeps its own localised labels in the i18n catalogs.

**Pack persistence:** migration `068` adds nullable `outlook` / `outlook_reason` columns to `briefing_packs`, **mutually exclusive with `assessment`** — NULL for short-range packs (which use the traffic light) and legacy packs. The flight list and briefing page show the outlook tendency in place of a verdict.

> **Three distinct horizons — keep them separate.** Since the pending-coverage
> feature (PR #362) the old "booking gate == dual-model horizon" equivalence no
> longer holds. There are now three boundaries:
> 1. **Booking cap = `MAX_BOOKING_LEAD_DAYS` (180 days)** — the only save-time
>    gate (`api/flights.py:_reject_if_beyond_booking_cap`); an absurdity guard,
>    not a forecast boundary.
> 2. **Forecast-coverage horizon = `dual_model_horizon_days()` (~9 days)** — last
>    lead day both global models reach. A flight saved beyond this is allowed but
>    **pending coverage** (`is_beyond_forecast_horizon` / `coverage_start_date`
>    in `fetch/variables.py`); it briefs automatically once it crosses in.
> 3. **Full-GRIB-briefing horizon = `ecmwf_grib_horizon_days()` (~8 days)** — the
>    outlook-regime boundary described in this section (192h ECMWF GRIB).
>
> This section's outlook boundary is #3. See the project memory note
> "Long-range outlook + dual horizons" and "Pending-coverage future flights".

### Deterministic Guardrails (`digest/guardrails.py`)

A **prompt/approach-independent safety layer** (`run_guardrails(digest, context) → list[Violation]`, pure, no LLM) that verifies promises the briefer prompt already makes, by checking the structured output against the raw context string it was generated from. Checks: **structure** (enum assessment, all fields present, per-field sentence/length bounds), **coordinate leak** (raw `58°N`/`8°W` that should have been converted to plain geography), **fabricated sources** (citing DWD/NWS/AFD when no `=== TEXT FORECASTS` section was provided), **number traceability** (every hPa/ft/FL figure in the output must fuzzily trace to a number in the context), **cloud group format** (`BKN010` already carries its altitude — "BKN010ft" / "BKN010–025ft" reads as tens of feet), **regulatory claim** (the briefing's lane is weather; no legal verdicts like "IFR is the only legal option"), and **convective/VFR consistency** (don't call VFR impossible *because of convection* when the Convective Character advisory is AMBER, i.e. circumnavigable — #294). Currently used to **gate CI on recorded eval output** (`tests/test_digest_assertions.py`); designed to also run against a live subset or in front of user-facing output. Bounds were recalibrated to real output in #253.

### Markdown Output

`format_digest_markdown(digest, snapshot)` produces output with assessment icon, labeled sections (SYNOPTIC / SPECIFIC CONCERNS / TREND / WATCH), and separator lines. Saved as `digest.md` inside the pack dir (`tasks/outputs.py`).

### DWD Synoptic Overview Side-Output

For Europe routes, the digest pipeline also fetches DWD German weather text, translates/extracts it via a cheap LLM (`digest/dwd_translate.py`, content-hash cached), and uses the result as briefer context. Two modes: a faithful translation for routes crossing Germany, and a condensed **extract** for routes that don't. The extract writes every DWD place as an English name plus a fixed coordinate from `_GAZETTEER` ("over southern Germany (~48.5°N 10.5°E)") — a bare name got repositioned by the briefer (LFAT→EGTF, Apr 2026), and coordinates the model guessed itself put Süddeutschland in Austria and "southern Europe". It may only restate timing and movement DWD gives (an "always include temporal progression" rule produced invented clearings and a wind decrease). Both prompts share `_GLOSSARY` (Hochnebel = low stratus, Nordmeer = Norwegian Sea, "Nacht zum X", gust categories). The cache file name carries a hash of model + prompt, so a change to either re-translates instead of serving old text. Writing a translation deletes that same text's files from other versions (and the pre-version `{hash}_{mode}.json`), so the cache doesn't grow with every prompt change. The extract keeps every sub-period, DWD uncertainty note, gust area (with Bft and its English name), thunder and fog area — a 3-6 sentence cap dropped them — so extracts run a little longer than before. `_split_translation` folds a section whose header names no input day (the model titling "the night into Saturday" `=== Samstag ===`) into the day before it. Blind A/B on 20 prod DWD inputs (2026-10-14/15, three judges' worth per set, against the German): major errors 54 (old prompt, Haiku 4.5) → 1 (current prompt, Haiku 5.5). The translated entries are also persisted as `pack_dir/dwd_overview.json` (`tasks/outputs.py:_save_dwd_overview`) and exposed via `GET /packs/{ts}/dwd-overview`.

**Plumbing:** `dwd_translated` is intentionally kept out of the LangGraph state (commit 2589691d, to keep LangSmith traces small). `run_digest()` attaches it to the returned dict post-graph so `outputs.py` can save it — this contract was silently broken from 2589691d (Mar 2026) until commit 6d722099 (May 2026) restored it. If 404s reappear, that's the wire to check first.

**UI gating:** `renderDWDOverview` in `web/ts/managers/briefing-ui.ts` is admin-only (`isAdmin` flag from `/auth/me`). Non-admins never see the section to keep the briefing UI focused; admins see it for debugging/inspection.

### System Prompt

`default.json` points `briefer` at `configs/weather_digest/prompts/briefer_v6.md` (#827, 2026-10-19): v5 with the equipage rules rewritten. The "you do not know the aircraft's equipage" clause is gone (the AIRCRAFT line says FIKI or not, and nothing more), and a "Read AIRCRAFT for icing" rule says the Icing card is already graded for the aircraft, FIKI is no licence to stay in ice, and the escape level is stated in one clause where icing is discussed. `configs/digest_guidance/tolerant.md` no longer assumes FIKI. `briefer_v5` was `briefer_v4` plus one wording rule (2026-10-09): an advisory marked `(minority view — only GFS sees RED; …)` carries one model's figures, so they are never written as agreement or used as the headline number, and the prompt says "the route analysis" instead of "our route analysis" (the model was echoing "our"). The minority-view label comes from `_format_route_advisories_context`: when the models matching a worst-of aggregate are outnumbered, the per-model line names them instead of calling the majority "outlier" (a tie or an aggregate no model matches keeps "outlier"). The label is plain English and reaches every config: `briefer_v2`/`v3`, the long-range and trip prompts never referenced either label, so `sonnet46.json` (rollback) and `openai.json` need no prompt change. `briefer_v4` is v3's guidance-at-the-end layout (cached head preset-independent) plus the #717 rules for Sonnet 5.5: name any firing model scheme before calling convection uncorroborated, a single-model RED is a caveat, read PILOT CAPABILITY before grading, same-day observations worse than the models can raise the colour, no rule plumbing in `assessment_reason`, no first person (`sonnet46.json` stays on v3); `openai.json` is still on `briefer_v2.md`. The `DigestConfig.prompts.briefer` code default is `briefer_v1.md`, but the JSON always overrides it. The prompt sets an aviation weather briefer persona addressing a competent pilot (do NOT over-simplify), instructs the LLM to handle both NWS AFD (English — synthesize synoptic/aviation sections) and DWD text (German — translate), use aviation terminology, be direct about uncertainty. Avoids exposing internal section names (e.g. "ALTITUDE OPTIONS") in prose and renders numbered `watch_items` as a list. `briefer_longrange_v1.md` is the trimmed long-range counterpart (outlook tendency + model-agreement framing; see *Long-Range Outlook*).

The prompt contains a `{guidance}` placeholder that is replaced at runtime with a guidance preset. This controls how the LLM interprets advisory severity when producing the GREEN/AMBER/RED assessment.

### Digest Guidance Presets (`configs/digest_guidance/`)

Three preset files control assessment calibration:

| Preset | File | Philosophy |
|--------|------|------------|
| **Conservative** | `conservative.md` | Single RED = strong signal toward RED. Multiple AMBERs push toward RED. Favours cautious interpretation. |
| **Balanced** | `balanced.md` | Single RED requires investigation, not auto no-go. Meteorological judgment weighs the combination. (Default) |
| **Tolerant** | `tolerant.md` | For IFR/FIKI-equipped. AMBER icing/IMC is routine. RED reserved for genuinely unmanageable conditions. |

`index.json` provides localised names and descriptions (en/fr/de/es) for the frontend.

Presets are stored per-profile in `settings_json.digest_guidance` (read in `api/packs.py` when building briefing options). The system-template mapping — VFR Only → conservative, IFR Conservative → balanced, IFR FIKI → tolerant — is seed data in `configs/system_profiles.json`, not code.

The `WEATHERBRIEF_GUIDANCE_DIR` env var can override the guidance directory to allow updates without redeploying.

## Key Choices

- **LangGraph over plain function** — provides structured state management, easy node-level testing, and future extensibility (e.g., parallel text fetch + quant assembly)
- **Structured output via `with_structured_output()`** — Pydantic model enforced by the LLM provider, no manual JSON parsing
- **Config files, not code** — switching providers (Anthropic <-> OpenAI) is a JSON change.
  `_system_content()` is gated on the resolved provider for exactly this reason: it attaches
  an Anthropic-only `cache_control` breakpoint, which must not reach `ChatOpenAI`.
- **Prompt caching on the system block** — the tool schema plus system prompt (~4.2k tokens,
  ~30% of a request) sit before the pack context, and Anthropic renders `tools` → `system`
  → `messages`, so one breakpoint covers both. Since `briefer_v3` the breakpoint is on the
  *head* only and guidance lives in an uncached tail, so all three guidance presets share
  one entry. 1-hour TTL, chosen against measured inter-digest gaps; skipped for long-range,
  whose Haiku 4.5 prompt is below that model's 4096-token cacheable minimum. The TTL is
  **not** a local constant — it is `costs.DIGEST_CACHE_TTL`, and the rate card's write
  multiplier is derived from it, so the two cannot drift. See
  `designs/cost-attribution-design.md` for how the read/write split is priced.
- **Locale still forks the cached head, so caching is allowlisted** (`DigestConfig.cache_locales`,
  default `["en"]`). Guidance was collapsed into the tail; locale cannot be, because
  `_inject_locale` substitutes vocabulary tokens *throughout* the body and runs before the
  head/tail split. Each locale is therefore its own cache entry, and an entry only pays back
  above a ~53% hit rate — a locale too sparse to re-read inside the 1h TTL writes at 2x and
  reads back never. `resolve_locale_key()` collapses `None`, `"en"` and any unknown locale
  onto the same English head (one shared entry); `de`/`es`/`fr` bill a plain 1x until
  promoted, which is a **config edit decided from the ledger** — see below.

### Monitoring: when to promote a locale

Re-run against production alongside the monthly cache review. Add a locale to `cache_locales`
once it sustains more than roughly **one write per day** (below that, an entry costs more in
2x writes than it returns). `briefing_usage` keys on `timestamp`, not `created_at`, and the
long-range Haiku rows skip caching by design — filter to Sonnet or they drag the rate down.

```sql
SELECT COALESCE(JSON_UNQUOTE(JSON_EXTRACT(up.app_prefs_json,'$.locale')),'(none)') AS locale,
       COUNT(DISTINCT f.user_id) AS users, COUNT(*) AS digests,
       SUM(bu.llm_cache_read_tokens > 0)  AS hits,
       SUM(bu.llm_cache_write_tokens > 0) AS writes
FROM briefing_usage bu
JOIN flights f ON f.id = bu.flight_id
LEFT JOIN user_preferences up ON up.user_id = f.user_id
WHERE bu.timestamp >= DATE_SUB(NOW(), INTERVAL 30 DAY) AND bu.llm_model LIKE '%sonnet%'
GROUP BY locale ORDER BY digests DESC;
```

Baseline at 2026-08-11 (11 days): `(none)` 208 digests / 157 hits, `en` 171 / 121 — one shared
entry across 68 users. `de` 6 digests / 2 users / **0 hits, 2 writes** over gaps of 9 h to 8 d,
which is what the allowlist exists to stop.
- **Versioned prompts** — `briefer_v1.md` allows prompt iteration without code changes

## Gotchas

- LLM providers need API keys in environment (loaded via `.env` by `python-dotenv`)
- Text forecasts are region-dependent: NWS AFD (English) for US routes, DWD (German) for European routes — prompt handles both
- `with_structured_output()` behavior varies by provider (tool-calling vs JSON mode) — and by model: pick it per config with `structured_output`, never call `with_structured_output` directly for the briefer
- **Airport wind reaches the LLM in words, not arrows.** The advisory detail `RW27 ↓18 ←6` is the display format (web/iOS/email); `_format_route_advisories_context` rewrites it via `spell_out_runway_wind` (`analysis/advisories/airport_wind.py`, next to the encoder) to "headwind 18 kt, crosswind 6 kt from the right" — Sonnet 5.5 read the `↓` figure as crosswind in 4/15 eval briefings. Persisted `digest_context.txt` from before #717 still has arrows; the eval runners decode them on load
- **Models are printed by display label, never by slot key (#1018).** Every place the context (and `digest/text.py`) prints a model goes through `model_short_label()`: `[UKV]`, `[AROME]`, `[ECMWF]`, "only GFS sees RED". Lookups, dict keys and stored JSON stay on the key (`ukmo`, `meteofrance`). The escalated advisory note `(GFS: 1 of 3 models)` is labelled where it is built (`models/advisories._escalated_detail`), so the card and the prompt match. Persisted `digest_context.txt` from before #1018 still has lower-case keys
- `DigestState` uses `total=False` TypedDict — all keys optional, access via `.get()`
- `matplotlib.use("agg")` must be called before `import matplotlib.pyplot` in skewt.py

## Email Delivery (`notify/`)

The `notify/` package handles email delivery of digest outputs:

- **`notify/email.py`** — `send_briefing_email(recipients, flight, pack, pack_dir, base_url="", smtp_config=None)`: sends a lightweight plain+HTML alternative email (assessment summary from `digest.json` + `route_advisories.json`) with a link to the full web briefing — no PDF attachment. SMTP settings from `SmtpConfig.from_env()` (reads `SMTP_*` env vars).
- **`notify/admin_email.py`** — `send_new_user_notification(user, db)`: sends admin notification on new user signup with HMAC-signed one-click approval URL (7-day expiry). Targets `ADMIN_EMAILS` env var; logs URL in dev mode.
- **`notify/admin_email.py`** — `send_signup_refused_alert(refusal)`: admin alert when the signup limits refuse a new account (#1065; see multi-user-deployment.md "Signup limits").

**Email recipients**: the `/api/.../email` endpoint sends to the logged-in user's email (from the `users` table), not a global env var. This changed from the original `WEATHERBRIEF_EMAIL_RECIPIENTS` approach when multi-user support was added.

## References

- Pipeline orchestration: `pipeline.py` `execute_briefing()`
- Config files: `configs/weather_digest/`
- Report rendering: `report/render.py` — `render_html()`, `render_pdf()` via Jinja2 + WeasyPrint. GRAMET PDFs converted to PNG via PyMuPDF (`fitz`) for embedding as base64 data URIs in HTML reports.
- Data models: [data-models.md](./data-models.md)
- Fetch sources: [fetch.md](./fetch.md)
- Analysis inputs: [analysis.md](./analysis.md)
- Multi-user deployment: [multi-user-deployment.md](./multi-user-deployment.md)
