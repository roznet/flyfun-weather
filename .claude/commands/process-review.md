---
description: Watch a PR for the code-review bot's comment, then triage and act on it (fix blockers & push, or recommend merge + fix-on-main)
argument-hint: "[PR number] (default: PR for current branch)"
allowed-tools: Bash(gh:*), Bash(git:*), Bash(npm:*), Bash(pytest:*), Bash(source:*), Read, Edit, Write, Grep, Glob
---

# Process bot review

Watch the target PR for the code-review bot's review, then triage and act on it.

This command is the **only** entry point that watches a PR or acts on its
review and CI events. Other skills (e.g. `/implement-issue`) stop at opening
the PR, so running this is the user's explicit opt-in to the review loop.

## Target PR

- If `$ARGUMENTS` is a number, that is the PR.
- Otherwise resolve the PR for the current branch:
  `gh pr view --json number,headRefName,headRefOid,url`
- If there is no PR for the current branch, stop and tell me.

## The review bot

The reviewer is the GitHub user **`claude`**, driven by a **GitHub Action that fires automatically on every push** to the PR. It posts a single **top-level PR comment** (not inline threads) whose **first line is `## Code Review`**, grouping findings under `### Critical` / `### Important` / `### Minor`. A clean review posts a brief approval comment with no findings.

That shape is pinned in `.claude/commands/code-review.md` ("Output format"), but **match on the first line *containing* "Code Review", not on the exact `##` decoration**, so a change in the bot's markdown degrades into a cosmetic mismatch rather than a watch that silently never fires.

Because it is a top-level comment, it is **not** a GitHub "Review": `gh pr view --json reviews` and the inline `pulls/<n>/comments` endpoint are both always empty for this bot — an empty result there means nothing. The login also differs by API: `.author.login` is `claude` via `gh pr view --json comments` (used below), but `user.login` is `claude[bot]` via REST `issues/<n>/comments`. Keep the two straight if you change the query.

**Cost model — every push = one full review round.** Because the Action re-reviews on each push, an extra push is not free. Two rules follow:
1. **Only push when there's a real blocker to fix.** If the findings are cosmetic-only, do *not* push — merge and fix on main, so you don't trigger (and wait on) another round.
2. **If you're pushing anyway, batch in everything worth doing.** Once a blocker forces a push, the round is already paid for — so apply *every* fix you judge worth doing in that same push, cosmetic ones included. Don't defer a worthwhile fix to main when you're already pushing. (Deferral is only for the no-blocker case in rule 1.)

Never manually re-trigger the bot; pushing is what triggers it.

## Step 0 — Can the review run at all? (before waiting)

The review Action, Tests and the stage-labels Action all trigger on `pull_request`, and **GitHub creates no `pull_request` run while the PR has a merge conflict**: no run, not even a queued one, so waiting for the review would wait for something that will never come (PR #830 waited 26 min on exactly this). Check first:

`gh pr view <num> --json mergeable,mergeStateStatus` (via the GitHub connector: `pull_request_read` `get`, fields `mergeable` / `mergeable_state`).

- `CONFLICTING` / `dirty` → **do not watch.** Name the conflicting files (`git fetch origin main && git merge-tree --write-tree --name-only origin/main HEAD`; needs git ≥ 2.38, else do a throwaway `git merge --no-commit --no-ff origin/main`, read `git diff --name-only --diff-filter=U`, then `git merge --abort`), tell me the review cannot run until the conflict is resolved, and offer the rebase as in Step 2 (wait for my go-ahead). After the rebase is pushed, start Step 1 from the new head.
- `UNKNOWN` / `null` → GitHub computes mergeability lazily; query again after ~30 s before deciding.
- `MERGEABLE` (any `mergeStateStatus` other than `DIRTY`) → go on to Step 1.

Also, if a few minutes into Step 1 there is still **no workflow run for the head commit** (Actions list for the branch, or `gh run list --branch <head>`), re-check mergeability before waiting any longer: `main` may have moved into a conflict after the push.

## Step 1 — Wait for the review (watch)

"Ready" = a comment by `claude` whose **first line contains "Code Review"** (any markdown decoration) that was created **after the latest commit on the PR branch**. This is a PR-branch-freshness check (so we don't act on a stale review from a previous round) — it is *not* about whether `main` has moved; that's handled separately in Step 2.

First capture the reference time — the head commit date:
`gh pr view <num> --json commits --jq '.commits[-1].committedDate'`

Then wait for the review. **Prefer a GitHub MCP subscription if one is connected; otherwise fall back to `gh` polling.**

**Path A — GitHub MCP subscribe (preferred, event-driven).** If a GitHub MCP server is connected to this session, check whether it exposes a PR-activity / comment subscription tool (look via ToolSearch for names like `subscribe`, `pr activity`, `watch`, `pull request comments`). If so, subscribe to this PR's comment/review activity and let the server's change-notifications wake you, instead of polling. When woken, apply the same freshness filter (author `claude`, first line contains "Code Review", created after the head commit date). Only use this if such a tool actually exists in the session — do not invent a server.

**Path B — `gh` polling (fallback).** If no GitHub MCP server / subscribe tool is available, poll. There is no push/long-poll channel for `gh`, so poll *efficiently* — sleep-and-recheck via the harness scheduler (ScheduleWakeup) or a background Bash loop, **not** a tight token-burning loop. Latest-wins query (note: `gh --jq` does **not** accept `--arg`, so pipe to standalone `jq`):
```
gh pr view <num> --json comments | jq -r --arg t "<head-date>" \
  '[.comments[] | select(.author.login=="claude" and .createdAt > $t
    and ((.body | split("\n")[0]) | test("Code Review"; "i")))] | last | (.body // "NO_REVIEW_YET")'
```
Poll about every 60s. **Do not block on a foreground `sleep`** (the harness blocks it) — run the poll as a background Bash loop that exits 0 once the comment is found, or use ScheduleWakeup to re-check.

**Either path:** give up after ~20 min and report that no review appeared. Before reporting, re-run the Step 0 check and say which it was: a conflict (name the files), or no run for the head with the PR mergeable (the Action did not fire — tell me so I can look).

## Step 2 — Check for main divergence (before fixing)

Before making any blocker fixes, check whether the PR branch is behind `main`:
`gh pr view <num> --json mergeStateStatus,baseRefName` and/or `git fetch origin main && git rev-list --left-right --count origin/main...HEAD`.

If the PR is conflicting, Step 0 has already stopped the watch and asked; this step is for a branch that is behind but still mergeable. If `main` has moved ahead, **warn me and offer to rebase the PR branch onto `main` first** (I prefer `--rebase`) so fixes land on top of current main and don't reintroduce resolved conflicts. **Do not auto-rebase** — wait for my go-ahead, since a rebase can need conflict resolution. If the branch is up to date, proceed.

## Step 3 — Triage

Read the full review body. Classify every finding into one of three buckets. **Be strict about what counts as a blocker** (per my standing preference): only correctness/logic/security/data-loss issues and clear design-intent violations block a merge.

- **Blocker** — bug, logic error, security issue, data corruption, broken behavior, or a real architecture/design-doc violation. Anything the bot put under **Critical**, and **Important** findings that are genuinely about correctness.
- **Cosmetic / non-blocking** — naming, comments, micro-optimizations, style, "consider…" suggestions with no behavioral impact. Most **Minor** findings.
- **Unsure** — you cannot confidently tell whether it changes behavior, or fixing it on the PR vs. on main is a judgment call.

Before acting, post a short triage summary to me: a one-line-per-finding table with bucket + your reasoning. Then proceed per the rules below.

## Step 4 — Act

**Blockers → fix and push to the PR branch.**
- Make the fixes. Reuse existing helpers; check sibling modules if the bot flagged a pattern that repeats (cross-metric/cross-model).
- Sanity-check before pushing: run the relevant tests (for frontend, `npx tsc --noEmit` and `npx vitest run` in `web/`, not `npm run build`: the devserver's esbuild owns `dist/`), and re-read the finding to confirm the fix actually addresses it.
- Stage **specific paths** (never `git add -A` — it pulls in `.claude` runtime files). Commit with a message referencing the finding, and end the commit body with the standard `Co-Authored-By` trailer.
- Push to the PR branch. Then post a reply comment on the PR summarizing what was fixed and what was deferred (audit trail), so the next review round has context.

**Cosmetic / non-blocking only → recommend merge + fix-on-main.**
- Label the PR ready for the owner's decision: `python3 scripts/ops/stage_labels.py pr <num> to-land`.
- Do **not** push to the PR for these — a push would trigger another full review-Action round for no real gain. Tell me they're non-blocking and recommend merging (I prefer `--rebase` for clean history), then folding the cosmetic fixes into a small direct-to-main commit afterward.
- List the deferred items concretely so they're not lost — offer to either (a) apply them as a direct commit on main after merge, or (b) open a tracking issue.

**Unsure → ask me.**
- Present the specific finding and ask: fix on the PR, or merge and fix on main? Don't guess when guessing is costlier than the round-trip.
- Flag it so the PR list shows it: `python3 scripts/ops/stage_labels.py flag <num> question`; `unflag` once I've answered.

**Mixed (blockers + cosmetic)** → you're pushing for the blockers anyway, so **batch in every cosmetic fix worth doing** in the same push (the review round is already paid for). Only skip a cosmetic item if it's genuinely not worth doing at all — not because it's "merely cosmetic." Don't split worthwhile fixes across the PR and main when one push covers both.

**Clean review (no findings)** → confirm CI checks are green (`gh pr checks <num>`), label it `python3 scripts/ops/stage_labels.py pr <num> to-land`, then tell me it's ready and recommend merge (`--rebase`). Don't auto-merge.

**In the cloud (`CLAUDE_CODE_REMOTE=true`), and the PR needs the Mac** (`mac` flag, or something that couldn't be tested here) → once CI and the review have settled, post `## Handoff → Mac` (`designs/cloud-handoff.md`), then stop pushing to the branch.

**Stage labels otherwise take care of themselves** (`designs/stage-labels.md`): your push sets the PR `working`, the bot's next review sets it back to `to-review`. Only `to-land` and `question` are yours to set here; never edit stage labels with `gh pr edit`.

## Notes / guardrails

- **Never merge automatically** — always leave the merge to me. You may run the merge only if I explicitly say so.
- After pushing blocker fixes, the review Action fires automatically and posts a fresh round — **do not re-trigger it.** Loop back to Step 1 to pick up that next review, but **cap it at 2 rounds** — after that, summarize remaining findings and hand back to me rather than iterating indefinitely.
- If any flagged issue traces to an externally-reported GitHub issue, remember the `Addresses #N` convention (in PR body and commit) so the deploy skill can close it.
- Keep me in the loop with concise narration: what the bot found, your triage, what you pushed, what you deferred.
