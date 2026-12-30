---
name: land-pr
description: Land a PR the user has judged ready — check CI and the review bot, verify native app code locally (iOS and Android build, unit and the affected UI journeys) when CI didn't, merge with rebase, finish every remaining finding directly on main, tidy bookkeeping, and finish with a short landing summary and what /deploy will need. Runs on the Mac, or in the cloud (Claude Code on the web) for PRs with no native or Mac-only work — in the cloud it stops before merging anything else. Invoke with the PR number. Never deploys.
disable-model-invocation: true
---

# Land PR

The user runs this once they have **decided** the PR lands. That decision is theirs:
everything still open — review findings, follow-ups, polish — gets finished with
direct commits on `main` after the merge, not by another PR round. Your job is to
land it cleanly, finish it on main, and hand back a summary they can absorb in a
minute.

**Only three things pause before the merge:**
1. **In the cloud, a PR with native-app or Mac-only work** (Step 0). This one is a
   hard stop, not an option to override: the checks and the on-main fixes it needs
   can't be done there.
2. Native app code (iOS or Android) that **doesn't compile or whose tests fail**
   (Step 2).
3. Something that **can't be fixed after the merge**: a close keyword that would
   wrongly close an outside reporter's issue, or a finding that would cause data loss
   or a security hole the moment it's live.

When you pause, **never run `/process-review` or anything else yourself.** Flag the
PR (`python3 scripts/ops/stage_labels.py flag <n> question`; in the cloud add
`--repo roznet/flyfun-weather`), report what you found
and offer the options (fix on the branch, land anyway and fix on main, send it back
through `/process-review`), with your recommendation. The user decides.

Run heavy jobs (xcodebuild, gradle, full pytest) one at a time, never concurrently.

## Inputs

- `<pr-number>` — required; if missing, use the PR for the current branch, else ask
  and stop.

## Step 0 — Know where you are

Detect, don't assume. The gate is about **what this machine can verify**, not
where the checkout lives:

- **Cloud (Claude Code on the web)** if `CLAUDE_CODE_REMOTE=true`.
- Otherwise, **Mac** only if it is macOS with Xcode (`uname` is `Darwin` and
  `command -v xcodebuild` succeeds). Any other machine can't run Step 2 either, so
  treat it like the cloud for the gate, whatever folder the checkout is in.

**On the Mac:** everything below applies as written. `gh` must run with the sandbox
disabled, otherwise it returns empty with exit 0.

**In the cloud (or any machine that isn't the Mac): the gate.** Before Step 1,
list the PR's changed files and labels.
**Stop** if any of these hold:
- a changed path under `app/` (`app/flyfun-weather/` is iOS, `app/android/` is Android);
- the PR carries the `mac` label (set automatically for `app/`, by hand for GRIB or
  prod-data tests that need the Mac).

The cloud has no Xcode, no Android SDK or emulator, and no prod data, so Step 2
can't run, and Step 4 couldn't build a Swift or Kotlin fix before pushing it to main.
A green CI doesn't cover it either: on a PR, iOS CI only compiles and nothing runs the UI journeys. When you stop:
don't merge, push, comment or relabel. Tell the user in two lines what needs the
Mac (which paths or which label) and that the server side looked ready if it did,
and that `/land-pr <n>` on the Mac finishes it. The user can't waive this from the
cloud; on the Mac it's an ordinary run.

**Cloud mechanics** when the gate passes. They apply to **every** `gh` command and
`stage_labels.py` call below, including the pause note, Step 1 and Step 4:
- No `gh`: use the GitHub MCP tools (`pull_request_read` for state, files, checks
  and comments, `issue_read`, `merge_pull_request`, `issue_write`). If they're
  missing, stop and say so rather than guessing.
- `scripts/ops/stage_labels.py` needs `--repo roznet/flyfun-weather` (no `gh` to
  infer it).
- No worktrees, `main/` checkout or devserver: the container is a throwaway clone.
- The container doesn't outlive the session: everything ends up pushed, or in an
  issue the user approved, nothing left local. A proposed issue that isn't approved
  before the session ends lives only in the summary, so give enough there.

## Step 1 — Pre-merge checks

Mechanical checks first; only the cases marked **pause** stop the merge:

1. **State:** open, not draft, `mergeStateStatus` not `DIRTY` (conflicts).
   `gh pr view <n> --json state,isDraft,mergeStateStatus,headRefOid,baseRefName,body,commits`
   (cloud: `pull_request_read` `get`; `mergeable_state` `dirty` = conflicts).
2. **CI on the head commit:** `gh pr checks <n>` (cloud: `get_check_runs`). A
   workflow skipped by its own `paths-ignore` (e.g. `tests.yml` on a docs- or
   skills-only PR) isn't missing CI. Pending → carry on with 3 to 6 and see "CI still running"
   below; never call a pending run green. A failing check → **pause**
   only if it's a build/test failure in the PR's own code; a flaky or unrelated job
   can be noted and landed.
3. **Review bot:** read **every** round's comment by `claude` whose first line
   contains "Code Review", not just the last. If there's no review on the head commit,
   note it and carry on. The user chose to land.
4. **Triage every finding** still open across all rounds into "fix on main",
   "propose an issue (needs design)" or "skip (why)". **Pause** only for the narrow
   case above, data loss or security on going live. Regular bugs are fixed on main.
   "Propose an issue" never means filing one yourself (Step 4).
5. **Close keyword.** For each linked issue, check the author
   (`gh issue view <N> --json author`; cloud: `issue_read`). Issues filed by the user (`roznet`) → `Closes #N`.
   Issues from an **outside reporter** → must be `Addresses #N`, in the PR body
   **and** every commit body, because GitHub acts on the commit:
   `git log origin/<base>..<head> --format=%B | grep -inE "close[sd]?|fixe?s?|resolve[sd]?"`.
   A stray `closes #N` for an outside reporter → **pause** (merging would close their
   issue before they can use the fix, and that can't be undone quietly).
6. **Handoff:** read the last `## Handoff →` comment by `roznet` (`designs/cloud-handoff.md`). Its "Not tested" and
   "Do next" are part of your checks. If its commit isn't the head, read what changed since and
   say so: that alone is no reason to pause. No handoff → carry on. It is never the approval to merge.

### CI still running: don't wait for what a local run proves

The full suites take about a minute on the Mac and 6 to 12 on GitHub. So when a job is pending, start its local
equivalent right away, unless it already passed locally, and go on with the checks above meanwhile.

**A local pass counts** when all of these hold:
- **Same code:** it ran on a clean tree with the content of the PR's head commit (`git rev-parse <sha>^{tree}` gives
  the same hash), or on that head rebased on `origin/main`. If `origin/main` has since gained commits
  that touch the code under test, rebase in the throwaway worktree and run it again.
- **Same tests:** it covers everything the pending job runs. The workflow file is the list, not memory.
- **Seen result:** a test count and no failures, from this session, `jobq status`, or the PR's brief or handoff by `roznet`
  that names the commit. A bare exit code or "tests pass" isn't enough.

| Pending job | Local equivalent |
|---|---|
| `pytest` | `python -m pytest -q`, the whole suite |
| `typecheck + build + vitest` | in `web/`: `npx tsc --noEmit`, `npm run build`, `npx vitest run` |
| `playwright` | after that build, in `web/`: `E2E_PORT=8010 DATA_DIR=<tmp>/data DATABASE_URL=sqlite:///<tmp>/test.db JWT_SECRET=local-test ENVIRONMENT=development npx playwright test`. Without `E2E_PORT` it tests whatever server is on :8000, usually `main`'s |
| iOS `xcodebuild build-for-testing` | Step 2's unit target run through `jobq` (it builds the app and both test targets) |
| Android `gradlew test` | the Gradle command of `android.yml` through `jobq` |
| Alembic single head | none needed, it takes seconds: wait |

Run them in the PR's own worktree if it is clean, at the head commit and has its own venv; otherwise make one with
`scripts/ops/worktree_init.py <branch>`. Never in `main/`, and no `npm run build` where a devserver is running.
In the cloud this works for the Python and web jobs.

**Then merge at once, without asking:** the user decided this on 2026-12-30. Whichever passes first counts, the local
run or CI. Never call the pending job green: the summary says "local, CI still running".
Still wait for a job with no local equivalent, and for the review bot (about a minute). A check that has **failed** is never
skipped this way, whatever passed locally: look at why first.
**After the merge,** the Python, web and Android workflows run again on `main`. Watch them in the background and don't hold
the summary for them: speak up only if one fails. iOS doesn't run on `main` pushes; the nightly tests it.

## Step 2 — Native app verification (Mac only; only if the PR touches `app/`)

iOS (`app/flyfun-weather/`) below; for Android (`app/android/`) do the same with
the Android CI workflow (`android.yml`), a gradle build and unit tests, and the
affected instrumented UI tests (the nightly `android-ui-nightly.yml` covers them on
main, not the PR). If no UI test covers the change, say so.

1. **Unit target, always.** The iOS workflow only compiles (app and both test
   targets, since 2026-12-30): a green run says the head builds, not that a test
   passed. Run the unit target (`-only-testing:flyfun-weatherTests`) through `jobq`
   on the head, and read the count back from the `.xcresult`. It also stands in for
   a pending or missing CI build (Step 1).
2. **UI journeys (CI doesn't run these).** Check the head out in a throwaway
   worktree (`git worktree add ../land-<n> <head-sha>`); never switch `main/`.
   Find the XCUI tests that exercise the changed views (grep
   `flyfun-weatherUITests` for the touched view names and accessibility IDs) and run
   them by **type** name with `-only-testing:flyfun-weatherUITests/<Type>`. Read the
   count back from the `.xcresult` (`xcrun xcresulttool get test-results summary`):
   a filter that matches nothing still prints `TEST SUCCEEDED`. If no UI test covers
   the change, say so.
3. **Human-only checks.** List the specific screens and states the user should look
   at in the simulator (layout, iPhone vs iPad, landscape, dark mode) — only the ones
   this diff could affect. Screenshots via an XCUI attachment are a bonus, not a
   substitute.
4. A failing build or test → **pause**: report the failure (error excerpt, which
   test) and offer the options, with your recommendation. Usually that's a fix pushed
   to the branch, since the merge would otherwise break main.
5. Remove the throwaway worktree when done.

## Step 3 — Merge

- **Mac:** `gh pr merge <n> --rebase --delete-branch`. If the rebase doesn't apply,
  fall back to `--merge` and say so.
- **Cloud:** `merge_pull_request` with `rebase` and the head SHA you checked (same
  fallback). The cloud **can't delete the branch**: its git proxy refuses ref
  deletion and the GitHub tools have no delete call. Leave it and list it under
  "Left open" in the summary, unless the repo's "Automatically delete head
  branches" setting already removed it.
- Either way, confirm that the linked issues closed (or deliberately did not, for
  `Addresses`).

## Step 4 — Finish it on main

- Sync a **clean** checkout of `main` to `origin/main`. If `main/` has someone else's
  uncommitted changes, don't touch it — work from a clean checkout. Re-check the
  branch before committing.
- Apply **all** the "fix on main" findings, plus any small "Follow-ups noticed" from the
  brief. Anything that genuinely needs design thought is **proposed** as an issue,
  never filed on your own: **opening an issue is the user's decision.** Draft it
  (root cause, call sites, acceptance criteria), then list it under "Proposed issues"
  in the summary (Step 6) with *why* you think it needs one: what's broken, the
  pilot/owner impact, why it isn't a fix on main or a skip. Include the
  alternatives (fix now, narrow it, skip). The merge and the on-main fixes don't
  wait for this.
- **Only after the user approves** (in this session; adjust to what they said), file
  it: `gh issue create --label to-start …` if another agent could implement it from
  the body alone (cloud: `issue_write` with `labels: ["to-start"]`); a vaguer one gets
  no label and the Action marks it `to-plan` (`designs/stage-labels.md`). If they
  pick "fix now", do it as another `Follow-up to #<pr>` commit.
- Run the targeted tests for what you touched (web: `npx tsc --noEmit` / vitest in
  `web/`; Python: targeted pytest). **Swift / Kotlin:** build, unit tests, and the
  affected UI journey, on this Mac before pushing. **In the cloud,** run the full
  Python suite before pushing: `tests.yml` re-runs it on the push to main, but only
  after the commit has landed, and the review bot never sees a direct commit.
- One commit, `Follow-up to #<pr>: …`, specific paths only, attribution trailer.
  Push.

## Step 5 — Bookkeeping

- **Memory** (skip in the cloud, which has none): grep the memory dir for the issue/PR numbers. Any note that still
  calls this work pending, open, unmerged or "approved, not started" → update it to
  the landed state, or delete it if it's now only history.
- **Design docs (safety net):** `/implement-issue` should have updated the docs in
  the PR. Check the diff did. If it didn't, or your on-main fixes changed documented
  behaviour or choices, update the affected docs in the follow-up commit, scoped to
  what changed (locally `/sync-designs <doc path>`, never a full sync). Also fix any
  `designs/future/` status line the work made stale.
- **Local worktree** (Mac) for the PR branch: if it's clean and merged, remove it
  (`git worktree remove`); if it's dirty, leave it and say so.

## Step 6 — Landing summary

Final message, **≤ ~15 lines**, plain words. A condensed version of the PR's Owner's
brief, updated with what actually happened here:

```
## Landed #<pr> — <title>   (closes #N)

**What it does:** <one line, pilot/owner terms>
**For the pilot:** <visible change, or "nothing visible">
**Fixed on main after merge:** <commit sha — what; or "none">
**Verified:** <Mac | cloud> · CI <green on sha | still running at the merge: which jobs, and their local counts> · native unit <iOS/Android: CI / local | no app/ change> · UI journeys <which, N passed | none cover it | n/a>
**Your simulator check:** <specific screens/states, or "none needed">
**Deploy will need:** <migration / env var + container recreate / flag / prod command / app release — or "nothing special">
**User-facing (What's New candidate):** yes — <one-line pilot wording> | no
**Left open:** <deferred findings, decisions still pending — or "none">
**Proposed issues (not filed, your call):** <per issue: title · why it needs one · alternatives — or "none">
```

The summary's line limit doesn't apply to "Proposed issues": give each one enough
for the user to approve or redirect without opening the draft.

**Then post it for the cloud side,** which can't see this chat: `gh pr comment <n> --body-file <file>` with the short
`## Landed` format of `designs/cloud-handoff.md`. Public repo: nothing private in it.
In the cloud, post it with the GitHub tools and sign it `_cloud agent_`.

**Never deploy and never start `/deploy`.** Deploying is the user's separate,
confirmed step.
