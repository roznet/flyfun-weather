# iOS release reference

Background for the `release-ios` skill (`.claude/skills/release-ios/SKILL.md`, formerly
`archive`). The skill holds the release procedure; this doc holds the *why* — the reasoning
behind each pre-flight gate, the tagging convention, how reviewer sign-in works, and why app
release notes go to the App Store only.

Read the section the skill points you at. The skill is complete on its own for a normal
release.

## §A1 — Why both iPhone and iPad must run

`flyfun-weather` is a universal app (`TARGETED_DEVICE_FAMILY = "1,2,7"` — iPhone + iPad +
visionOS), and the flows the UI tests walk cross a real idiom fork. **"iPhone passes" does not
imply "iPad passes."**

`FlightListView` is a `NavigationSplitView` that collapses to the *list* on iPhone (compact)
but to the *detail pane*, behind a "Show Sidebar" toggle, on iPad portrait (regular). Other
surfaces branch on `horizontalSizeClass` too: `RouteMapView` dual metrics,
`BriefingContainerView`, `SkewTDetailView`, `AirportConditionsView`.

Concretely: the UI test's iPad-portrait branch in `revealFlightList()` — the "Show Sidebar"
tap — is *only* exercised when the suite actually runs on an iPad. An iPhone-only run leaves
that path untested and free to rot.

The iPad pass uses **portrait**, the idiom where the split-view fork lives.

**Both testable targets run together.** The `flyfun-weather` scheme's Test action includes
`flyfun-weatherTests` (unit) and `flyfun-weatherUITests` (UI), neither skipped. The UI tests
exercise the real app launch and the flight-list / add-flight flows — exactly what ships — so
do **not** skip or disable the UI target to make the build faster. A UI failure on *either*
idiom is a release blocker like any other test.

UI tests are slower and more sensitive to simulator state than unit tests. Use a generous
timeout, and if they flake on simulator boot, retry once before concluding there's a real
failure.

**Use concrete device names.** `generic/platform=iOS Simulator` can build-for-testing but
won't actually *run* the UI tests. List what's installed with
`xcrun simctl list devices available` and substitute the closest current iPhone / iPad if the
names in the skill aren't present.

> Scope note: running both idioms is the standard for the **archive** pre-flight — infrequent,
> and it ships universal. For the day-to-day dev inner loop an iPhone-only run is an acceptable
> fast gate.

**The nightly can stand in for the local UI passes.** `ios-ui-nightly.yml` runs the UI target
as two matrix legs, `UI (iPhone)` and `UI (iPad)`. When both passed on a commit and
`app/flyfun-weather` is unchanged since (version-bump lines aside), the code being archived
is the code CI drove, and `scripts/ios_ci.py gate` says `COVERED`. The archive then runs
only the unit target plus a short iPad smoke set locally — enough to prove this machine's
toolchain, which builds the archive, still builds and launches it. Before the iPad leg
existed this was not safe: on 2026-10-05 six journeys failed on iPad only while the
iPhone-only nightly was green on the same commit. A retry that passes counts as green for
the gate but is listed on the run page ("passed only on retry"); the same journey there two
nights running is a bug, not noise. The nightly also runs the unit target (`Unit` job, since
2026-12-30; PRs only compile). `gate` looks only at runs that are green as a whole, so a
red `Unit` job makes that night count for nothing, UI legs included.

## §A2 — Privacy declarations must match the web page

`PrivacyInfo.xcprivacy` and the web privacy page (`web/privacy.html`) must declare the same
data types. **Divergence between them is a common App Review nit**, so they are kept in sync
deliberately rather than incidentally.

Why each declared type is there:

| Type | Why |
|---|---|
| `NSPrivacyCollectedDataTypeEmailAddress` | Account identity |
| `NSPrivacyCollectedDataTypeName` | Account identity |
| `NSPrivacyCollectedDataTypeUserID` | Account identity |
| `NSPrivacyCollectedDataTypePreciseLocation` | Flight tracking uploads GPS fixes tied to the user's flight on the server — must be `Linked=true` (PIREPs were the original reason; their client UI was removed in #1024) |
| `NSPrivacyCollectedDataTypeOtherUserContent` | Flight routes, waypoints, debriefs, feedback |
| `NSPrivacyCollectedDataTypeProductInteraction` | API call counts, LLM token usage |

`ITSAppUsesNonExemptEncryption = false` in `Info.plist` declares HTTPS-only usage, which stops
App Store Connect demanding annual export-compliance documentation.

## §A3 — Tagging convention

Tags track the **marketing version only**, pattern `ios/{marketing_version}` — e.g. `ios/1.0`,
`ios/1.1`.

- Tags correspond to `MARKETING_VERSION`, **never** to `CURRENT_PROJECT_VERSION` (build number).
- A build-only bump does **not** create a new tag — it *moves* the existing tag for that
  version, so the tag always points at the latest build of that marketing version.
- Only patch / minor / major bumps create a genuinely new tag.

That's why the skill force-pushes on a build-only bump and plain-pushes on a version bump: the
force is the intended "move the pointer", not an accident.

## §A4 — Release-note style

Write for a pilot, not a changelog reader:

- Group related changes into bullets; don't mirror commits one-for-one.
- Plain language — no commit hashes, no technical jargon.
- Focus on features and fixes a user notices.
- Skip internal changes: tests, CI, refactoring, version bumps, doc syncs.
- 5–8 bullets maximum.

## §A5 — How reviewer sign-in works

App Review needs a working sign-in, which is delivered as a deep link in the review notes.

- The reviewer signs in through the app's `flyfunweather://auth?token=<jwt>` deep link. The JWT
  is **self-contained** — auth verifies the signature only, it does not hit the DB — so it
  only needs signing with the production `JWT_SECRET`. Dev checkouts have their own secret,
  so the script pipes itself into the production `weatherbrief` container over ssh and signs
  there; the production secret never leaves the droplet.
- The token is bound to a dedicated **"Sign in with Apple" test account** (private-relay
  email). That account already exists in the production DB; the script only issues a session
  token for it, it does not create the user.
- The standard `flyfun_common.auth.create_token` helper issues **7-day** tokens — too short for
  a review cycle. That's why a dedicated script exists with a configurable (default 60-day)
  expiry.
- **Tokens expire**, 7–60 days after minting, so the one in the current review notes may well
  be stale by the next submission. Mint fresh rather than assuming.

**Nothing sensitive is committed.** The script reads the reviewer identity from `.env`
(gitignored): `REVIEWER_USER_ID` / `REVIEWER_EMAIL` /
`REVIEWER_NAME`. A fresh checkout missing these gets an error naming the missing variable —
re-add them to `.env`; they are absent from the repo by design.

> `--local` signs with the current environment's `JWT_SECRET` instead (used inside the
> container, or for a token against a local devserver). A `--local` token from a dev
> checkout does not work against production.

## §A6 — Release notes: App Store only, no release-stream entry

The App Store "What's New" text is the only place app release notes go. The skill saves them as
`release-notes/ios-{version}.txt` and `asc.py stage --notes-file` pushes that file, so the
committed text is what the store shows.

**History.** #550 (2026-08) added an `app_release` entry in the site's What's New stream for
every shipped version: drafted at archive as `release-notes/ios-{version}.json`, published at
App Store approval, body = the App Store bullets. 1.6–1.19 have those files. On 2026-11-15 the
owner dropped it for both apps (iOS 1.20, Android 1.1): app notes belong in the store, and the
web stream stays for server-side news. The `app_release` / `android_release` categories, the
web install call to action and `release-notes/ios-backfill.json` are still in place, so the
practice can come back without code changes.

**The stream is not platform-filtered.** Most entries (a new advisory, a threshold change) reach
app users the moment the server deploys, with no app release involved. If a release ever does
deserve a web announcement, write it as an ordinary feature entry at deploy time, not as a copy
of the store notes.

## §A7 — App Store Connect staging (`asc.py`)

The release used to end at "the archive is in Organizer" — the pilot then created the version
in App Store Connect, pasted the What's New text, uploaded via Organizer, and pasted the
reviewer link. `asc.py` does all four over the App Store Connect API. One copy serves every
app: it is in the `quickutils` repo (`~/.local/bin/asc.py`), with its tests, so fix it there. What
is specific to this app (bundle id, team, env files) is in `release.toml`.

**`submit` exists, but only the owner triggers it.** Everything else in the chain is
reversible: a version's metadata can be rewritten, its build swapped, the whole version
deleted. Submitting to App Review is the one step that hands control to Apple, and with
`AFTER_APPROVAL` approval ships it. Until 2026-12-17 the tool had no submit path at all. The
owner then asked for one, so as not to have to open the web UI, on two conditions: it is
never part of `stage` or `/release-ios`, and an agent runs it only when the owner explicitly
asks to submit that version. Its guard is that the owner names the exact
`--version X.Y --build N`. `submit_blockers` refuses unless the editable version has that
version string and a submittable state (`SUBMITTABLE_STATES`, narrower than
`EDITABLE_STATES`), the attached build is that (version, build) pair and `VALID`, and every
localization has What's New text. It also refuses when a version is already waiting for or in
review. Apple's model is a review submission (draft) holding items: `submit_version` reuses
an open `READY_FOR_REVIEW` draft (one per platform; the web UI leaves them behind), adds the
version if it is not already in it (and refuses a draft that holds anything else), then PATCHes `submitted: true`. Cancelling a submission
is still the web UI's job.

**Submitting is the only gate: versions release automatically on approval.** `stage` and
`ensure-version` default to `--release-type AFTER_APPROVAL` ("Automatically release this
version") and enforce it on a reused version too, not only at creation. The pilot decided to
ship by submitting; a second manual Release press after Apple approves added a wait and
no extra judgement. `MANUAL` and `SCHEDULED` remain available as explicit flags for a release
that must be held.

**Credentials never enter the repo.** This is a public checkout. `ASC_KEY_ID` and
`ASC_ISSUER_ID` live in the gitignored `.env` (documented by name, with empty values, in
`.env.sample`); the `.p8` itself lives outside the repo, defaulting to Apple's conventional
`~/.appstoreconnect/private_keys/AuthKey_<KEY_ID>.p8`, which is also where `xcodebuild` and
`altool` look. `*.p8` is gitignored as a backstop. The key needs the **App Manager** role —
a Developer-role key reads fine and then fails every write with a 403.

Unlike `APNS_KEY_P8`, there is no inline/base64 form. That shape exists for APNs because prod
injects the key through docker-compose `env_file`; `asc.py` runs only on a developer machine,
and `xcodebuild -authenticationKeyPath` wants a real file, so a path is the honest interface.

**Idempotency is the whole point.** A release rarely goes right first time — a rejected
binary, a typo in the notes, a bumped build number. Every subcommand is re-runnable:
`ensure-version` reuses the existing editable version (renaming it if the marketing version
moved) instead of failing on "version already exists", `set-notes` overwrites in place, and
attaching a build just moves a pointer. The correct response to a mistake is to re-run, never
to unwind.

**Two failure modes worth knowing:**

- *Version state has two spellings.* Apple added `appVersionState` alongside the older
  `appStoreState` and both may appear depending on which API revision serves the request.
  `Asc.state_of` prefers the new one and falls back. It returns `UNKNOWN` when neither is
  present, and `UNKNOWN` is deliberately absent from `EDITABLE_STATES` — an unparseable state
  must never read as "safe to edit".
- *Xcode can rewrite your build number.* The export options set
  `manageAppVersionAndBuildNumber: false`. Left at its default, Xcode may renumber the build
  during export, and the build that lands in App Store Connect then won't match the number
  `attach-build` searches for — which surfaces much later as a confusing "build not found".

**Build numbers are not unique on their own.** They repeat across marketing versions, so
`find_build` filters on the build number server-side and then matches the pre-release version
client-side to pin the (1.5, 11) pair. Filtering on the build number alone will eventually
attach the wrong binary.

## §A8 — App Store screenshots (`scripts/ios_screenshots.py`)

Screenshots are regenerated, not hand-made: `python3 scripts/ios_screenshots.py` runs
`ScreenshotUITests` on iPhone 17 (6.3", 1206x2622), iPhone 18 Pro Max (6.9", 1320x2868) and
iPad Pro 13" (2064x2752), with the status bar pinned to 9:41, and writes
`build/appstore-screenshots/<device>/<light|dark>/NN-screen.png`. `--appearance dark` adds a
dark set; `--wait` queues behind another `xcodebuild test`. The sizes follow Apple's table
(2026-10): iPhone needs 6.3" **and** 6.9" (or 6.5" in its place), iPad needs 13"; the store
scales the rest. Without the 6.9" set the 1.0-era 6.5" set would keep showing on large
iPhones. The set is six screens, the owner's pick (2026-12-01): `01-briefing`,
`03-cross-section`, `05-skewt`, `08-flights`, `09-live`, `10-cells-map` (numbers kept from the
longer set so the names stay stable), the same on every device and on Android.

**Only when the screens change.** A new App Store version inherits the previous version's
screenshots, so a release that didn't touch the screens needs neither a capture nor an
upload. Two layers make that automatic:

- `ios_screenshots.py --if-changed` skips the capture (~10 min) unless a file in
  `CAPTURE_INPUTS` — Views, ViewModels, assets, the showcase fixture and its repository, the
  journey, the script — changed since that device/appearance was captured. Each successful
  run records its commit per device and appearance in `build/appstore-screenshots/
  manifest.json`, keeping the entries a partial run (`--device X`) didn't touch; the export
  first clears the folder's old `NN-*.png`, so a screen the journey dropped can't linger. Models/Services are left out on purpose
  (almost every release touches them; a decoding change that alters a screen also breaks
  `FixtureShowcaseTests`). Run without the flag to force a capture.
- `asc.py screenshots` (or `stage --screenshots DIR`) compares each set's MD5s with the
  `sourceFileChecksum` App Store Connect keeps and leaves a matching set alone; otherwise it
  deletes what no local file matches, uploads the rest and reorders. A family that received
  a set loses its other sizes (the old 6.5" set) only when the required sizes remain. It
  refuses a set with two identical files — a sign the journey shot one screen twice — and
  deletes a second remote copy of the same shot. `stage` checks the screenshot folder before
  changing anything and syncs it last, after the build is attached, so a screenshot failure
  never costs the build its upload.

A capture re-dates the fixture to tomorrow, so a fresh capture always differs from the store
and always uploads: the decision lives in `--if-changed`, not in the checksums.

The journey drives the mock app on **two real flights** in `app/fixtures/showcase/`:
`showcase.json` (EGTF→LSGS 2026-10-12: IFR stratus at Fairoaks clearing to CAVOK over the
Alps; the ECMWF cross-section shows the terrain) for 01–08, and `showcase-live.json`
(EGTF→LFMD 2026-11-20, pinned on prod, at its 08:54Z tick: 77 of 558 NM flown, cells and
an EMBD TS SIGMET just ahead) for 09-live (Observed: airport cards + route ribbon) and
10-cells-map (the route map's radar cells alone: radar None, satellite and lightning off,
set as `@AppStorage` launch arguments). Choices baked into them:

- *Only what the app draws.* The fixture serves no live layer, no surface-chart manifest and
  no GRAMET, and the mock serves no radar/satellite tiles, so every screen is a native render
  of forecast data — no third-party imagery, nothing that reads as stale.
- *Always tomorrow.* `FixtureShowcase` shifts every date in the file by whole days at load so
  the flight departs tomorrow (UTC); the exporter presents the pack as D-1 (briefed the day
  before) so nothing is stamped in the future. Times of day are untouched.
- *The live flight is today, at its tick.* `showcase-live.json` (it has a `live.tick_at`)
  shifts to today instead, keeps its D-0 pack, and loading it pins `AppClock` (device clock +
  an offset only this DEBUG mock sets) 3 min after the tick, so ages, staleness and the live
  window read as they did in flight. The flight list, briefing, Observed and map read
  `AppClock`; caches and intents keep `Date()`. The exporter (`--live --tick HH:MM`) adds the
  `/live/at` tick and the cell frame that tick's ribbon was built from, with the listing from
  the server's own `frames_status`. Cell display files live 24 h on the droplet: the exporter
  reads them from the eval-set's `demo-fixtures/<flight>/cells/` (copied off the mini's
  `observed-archive/cells/display`; 20 Nov is in the NAS `keep-days.json`).
- *Same fixtures on Android.* `scripts/capture/android_store.py` runs the Play set from them
  (see `designs/android-play-release.md`).
- *ECMWF only, fictional aircraft.* The repo is public: the exporter keeps one model's
  soundings (1.1 MB of JSON instead of ~4 MB) and swaps the aircraft for `ZZ-DEMO`, and
  refuses to write if the real registration survives.
- *Raw dump kept privately.* `scripts/export_showcase_fixture_ios.py fetch` saves every
  endpoint, all models, to the eval-set repo (`demo-fixtures/<flight>/api_responses.json.gz`);
  `trim` rebuilds the fixture from it after prod retention has dropped the flight. To switch
  flights: `scripts/ops/import_flight.py <id>`, then `export_showcase_fixture_ios.py all <id>`
  against the devserver, and update `ScreenshotUITests.cardPrefix` and the unit test's route.

`FixtureShowcaseTests` (unit target, so the nightly and the Mac run before a merge) fails when the fixture stops decoding against the
DTOs — re-run the `trim` step then. The journey itself runs only on demand.

Screenshots of *any* flight, for docs and talks rather than the store, come from the live app
against the devserver instead: `scripts/capture/ios.py --flight ID`, see
[flight-captures.md](../flight-captures.md).
