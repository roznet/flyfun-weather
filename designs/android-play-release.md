# Android App: Google Play Release

> How the Android app reaches Google Play: `scripts/play.py` + `/release-android`,
> the upload key, and what only the owner can do in Play Console. Ported from
> flyfun-forms (its `designs/future/android-play-release.md`, `scripts/play.py`,
> `/release-android`), which shipped 1.0 through the same tooling on 2026-10-17.

## Tooling

- **`scripts/play.py`** drives the Google Play Developer API (v3) the way
  `scripts/asc.py` drives App Store Connect: `status`, `upload` (bundle + release
  notes onto a track), `promote`, `rollout`, `listing` (text and images from
  `app/android/play/listing/`), `testers`. Every write is a Play *edit*;
  `--dry-run` has Google validate the edit, then discards it. Production refuses
  to run without `--yes-production` (the counterpart of `asc.py` having no
  `submit`), and a new production release must say `--rollout <fraction>` or
  `--full`. The file is the forms script with a different default package —
  fix a bug in one, port it to the other.
- **`/release-android`** (`.claude/skills/release-android/`) is the `/release-ios`
  counterpart: pre-flight, bump, `bundleRelease`, certificate check, tag
  `android/X.Y`, release notes `release-notes/android-X.Y.txt` (≤500 chars, plain
  text — Play's limit), upload to `internal` by default.
- **The first bundle goes through the API too.** Only creating the app needs the
  Console. Until an app's first production release, releases must be
  `--status draft` (Google's rule for an unpublished app); flyfun-weather is past
  that since 1.0 reached production on 2026-11-12.

## What's New entry (`android_release`)

Every production version gets one `android_release` entry in the site's What's
New stream (`system_messages`), mirroring iOS's `app_release`
([references/ios-release.md](./references/ios-release.md) §A6): drafted with the
notes as `release-notes/android-X.Y.json`, body = the Play notes verbatim, title
`Android X.Y: <headline>`, published with `python -m weatherbrief.release import -`
only once the production rollout is live (`/release-android` Step 8b).
Testing-track builds get no entry.

- **A separate category, not a platform field.** Android got its own category
  rather than a `platform` column on `app_release`: no migration, and shipped iOS
  builds and prod rows keep meaning what they mean (`app_release` = App Store).
  The cost is that the name `app_release` reads platform-neutral but is iOS-only.
- **Per-client rendering.** The web picks the install button from the category
  (`installCtaHtml` in `help-main.ts`: App Store for `app_release`, Google Play
  for `android_release`); iOS `SystemMessage.categoryLabel` and Android
  `SystemMessageResponse.categoryLabel` show "iOS app" / "Android app" chips and
  no install button. The stream is not filtered by platform, so iOS users also
  see Android release entries and vice versa.

## Credentials (outside the repo — public repo)

| What | Where |
|---|---|
| Service account (one for every FlyFun app) | `~/.googleplaystore/private_keys/play-service-account.json`, or `PLAY_SERVICE_ACCOUNT_JSON`. Needs this app granted in Play Console → Users and permissions |
| Upload key | `~/.googleplaystore/private_keys/flyfun-weather-upload.jks`, alias `upload`, certificate SHA-256 `91:D5:8A:76:69:4C:99:5F:6A:48:A5:43:DD:9F:EE:3E:20:24:03:C2:B4:C2:85:41:B9:6F:10:FC:3B:09:67:CC` |
| Its passwords | `~/.googleplaystore/flyfun-weather-keystore.properties`, symlinked as `app/android/keystore.properties` (gitignored) |
| Firebase app config (FCM push) | `~/.googleplaystore/flyfun-weather-google-services.json`, symlinked as `app/android/app/google-services.json` (gitignored); Firebase project `flyfun-weather-494e0`. A release build fails without it |
| Firebase server key | the project's service account (Firebase console → Project settings → Service accounts), base64 in prod `.env` as `FCM_SERVICE_ACCOUNT_JSON` |
| Python deps | `pip install -e '.[release]'` (google-auth) |

Forms has its own upload key (`flyfun-forms-upload.jks`, `keystore.properties`);
the two apps never share one. **Back the upload key and its properties file
up** — a lost upload key can be reset through Play support, but that takes days.

`app/android/app/build.gradle.kts` signs `bundleRelease` with the key when
`keystore.properties` is present; without it the bundle is unsigned and Play
rejects it. Play App Signing (mandatory) holds the real app signing key; the
upload key only proves uploads come from us.

## Versions

Android versions independently of iOS, as forms does: Play's first release is
**1.0 (code 1)**. `versionCode` goes up on every upload, test tracks included,
and can never go down. Tags are `android/<versionName>`.

## App Links

`deploy/weather.flyfun.aero.caddy` serves `/.well-known/assetlinks.json` with both
the Play App Signing certificate and the upload key. Keep `/auth/callback` out of
the `https` App Links `<intent-filter>` in `AndroidManifest.xml` (`pathPrefix="/auth/callback"`
would intercept Google's redirect to `https://weather.flyfun.aero/auth/callback/google`
before it reaches the server). OAuth sign-in uses the `flyfunweather://` scheme.

## Owner checklist (Play Console)

1. Create the app (done 2026-10-19): name "FlyFun Weather", free. The package
   name comes from the first upload (1.0 (1), internal, draft) and is now fixed
   as `aero.flyfun.weather`. The default language is en-US, so `default/` and
   the release notes land there.
2. Users and permissions → invite the service account with release and store
   listing access to this app. `play.py status` then answers instead of
   "Package not found".
3. **Closed test, 12 testers × 14 days** (personal account rule, per app). Reuse
   forms' tester Google Group: `play.py testers --track closed --group …`.
   Done; production access granted and 1.0 released on 2026-11-12.
4. App content forms — drafted below.
5. Store listing: `app/android/play/listing/default/` (title, short and full
   description, `icon.png` 512² from the iOS `AppLogo.png`, `feature-graphic.png`
   1024×500), pushed with `play.py listing --images`, which takes the phone
   screenshots from `build/playstore-screenshots/phone/`. They are generated, so not
   in git (like iOS's `build/appstore-screenshots/`; owner's rule, 2026-12-04), and
   never hand-made: `scripts/capture/android_store.py`
   runs `ShowcaseScreenshotJourney` on the iOS store set's showcase fixtures
   (`app/fixtures/showcase/`, see `designs/references/ios-release.md` §A8) and
   writes `build/playstore-screenshots/phone/NN-<screen>.png`: the same six screens as the App Store set
   (briefing, cross-section, Skew-T, flights, the live Observed tab and the
   radar-cells map). The
   fixtures ride in the test APK as assets and are copied into the app's files
   dir (`FLYFUN_MOCK_SHOWCASE[_LIVE]` extras, debug only): neither app build
   packages them. `ShowcaseFixture` shifts the dates as iOS does and pins
   `AppClock` after the live tick. The script pins `ANDROID_SERIAL` to the
   emulator, so a phone on Wi-Fi adb never gets the debug build. No tablet set yet.

## App content (drafted answers)

- **Privacy policy:** `https://weather.flyfun.aero/privacy.html`.
- **Account deletion:** in-app at Settings → Delete Account (`DELETE /auth/account`,
  also clears the local briefing cache); web URL
  `https://weather.flyfun.aero/privacy.html#account-deletion` (the web app has
  the same Settings action).
- **App access:** briefings need sign-in. Give reviewers a `scope: review` token
  deep link (`scripts/mint_reviewer_token.py`, as for App Review), or point them
  at "Explore Demo Briefings" on the sign-in screen, which works without an account.
- **Foreground service (location):** `FlightTrackingService` is
  `foregroundServiceType="location"`, started only by the pilot from the Observed
  tab to place the aircraft on the route in flight. The declaration needs a short
  video of starting tracking. No `ACCESS_BACKGROUND_LOCATION`, so no background
  location declaration.
- **Ads:** none. **Target audience:** 18+. **Content rating (IARC):** utility,
  no user interaction features beyond pilot reports → expect Everyone / PEGI 3.
- **Data safety:**
  - *Collected:* email address and name (account management, app functionality);
    precise location, only while the pilot runs flight tracking, sent to the
    server and kept with the flight (app functionality); other user content —
    flights, aircraft, debriefs, feedback (app functionality). PIREPs left
    this list when #1024 removed the PIREP client UI; drop them from the Play
    form if it still lists them.
    FCM push token (device or other IDs; app functionality).
  - *Shared:* none (LLM and weather providers act as service providers).
  - *Encrypted in transit:* yes. *Deletion:* yes, in-app plus the web URL.

## R8 and pinned transitive SDKs

- R8 is on for release (`isMinifyEnabled`, `isShrinkResources`): Play flags a bundle with 0%
  obfuscation. Keep rules live in `app/proguard-rules.pro` (kotlinx.serialization serializers
  under `aero.flyfun.**`). The bundle embeds `mapping.txt` under `BUNDLE-METADATA`, so Play
  deobfuscates crash stacks with no separate upload. Debug builds and the instrumented journeys
  stay unminified, so a change that adds reflection or a new serialization pattern needs a
  release drive on the emulator. The first R8 build (2026-12) was driven in demo mode only:
  flights list, briefing tabs, cross-section and skew-T.
- `androidx.fragment` is declared only to pin it: firebase-messaging drags in 1.1.0 through
  `play-services-base`, which Play reports as an outdated SDK. Bump it when Play flags it again.

## Not yet done

- R8 release build: drive sign-in, live server responses and FCM push before shipping it.
- Tablet screenshots (`tenInchScreenshots`): add a tablet AVD to `android_store.py`.
