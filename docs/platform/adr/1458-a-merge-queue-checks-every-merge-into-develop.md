# ADR-1458: A merge queue checks every merge into develop on its merge result

Status: Accepted (2026-12-16), on the owner's order "alles fixen" after develop turned red; the ruleset step of section 4 is withdrawn by the owner's order of 2026-12-21, so no merge queue of develop is applied.
Amends [ADR-902](902-no-ci-before-review-1.md) (the event `merge_group`, refused there, is allowed for `platform-pr-check` alone) and [ADR-957](957-fewer-ci-runs-per-head.md) (`platform-pr-check` also runs on the merge queue, and the canceller leaves the queue's branches alone).
Amended by [ADR-1471](1471-a-merge-queue-on-develop.md) in sections 4 and 5: the merge that enqueues is the hub's own merge of P6 of ADR-1316, never the device's (step 1), and the queue with its required check is a ruleset of its own, `develop merge queue` (step 2).
The queue takes one entry at a time without batching, with a check timeout of 15 minutes, and the hub orders no direct merge on a base that requires the queue.
Section 4 is withdrawn by the owner's order of 2026-12-21 ([ADR-1921](1921-the-develop-merge-gate-requires-the-release-gates-light-jobs.md), "Correction of 2026-12-21 (owner order)"): no ruleset of `develop` requires a status check or a merge queue, and none is applied, so a person's merge by hand into `develop` is never blocked on a check.
Changed by the amendment of 2026-12-27 of ADR-1921: a ruleset of `develop` requires the light checks of the head and holds a person's merge as well; the merge queue stays withdrawn.

- [KONZEPT](../KONZEPT.md): [E-60](../KONZEPT.md#e-60)
- Deviates from DESIGN.md: no
- Summary: As decided, and not applied since the owner's order of 2026-12-21 (last line): every pull request into develop is merged through GitHub's merge queue, which runs the required check `check` of `platform-pr-check` on the pull request's merge result with the newest develop (and with the entries ahead of it in the queue) and merges only when that run passed.
  Two pull requests that each pass `check` alone can no longer turn `check` on develop red together; `platform-static` (lint, format, types) stays outside the queue (section 5).
  Changed by [ADR-1921](1921-the-develop-merge-gate-requires-the-release-gates-light-jobs.md): `static` is a required check of the platform's merges now and names the queue's trigger as well.
  Withdrawn by the owner's order of 2026-12-21 (correction of ADR-1921): no merge queue of develop is applied and section 4 is withdrawn, so no pull request is merged through a queue; `check` and `static` only name the dormant `merge_group` trigger.

The owner, 2026-12-16, after the release pull request develop -> staging turned red:

> https://github.com/DFXswiss/agent/pull/1436 ci rot, fix it

and, for the repair and its prevention:

> alles fixen

## 1. Context

On 2026-12-16 #1446 and #1440 renamed the same two entries of `docs/platform/hub-call-inventory.md` differently and were merged 96 seconds apart.
Each was green on its own head; together they listed two routes twice, and `check` failed on develop and on the release pull request #1436 (repaired by #1456).

The light checks of a pull request run on its head (ADR-902), against the develop the head was based on.
Nothing ran them on the combination before it landed: develop does not require a branch to be up to date with its base, there was no merge queue, and both auto-merge (ADR-695) and a person's merge judge the light checks of the head, not of the merge result.
The first run on the combined content was the push run of develop, after the merge.

## 2. Options

- A merge queue for develop (chosen): GitHub builds the merge result of each queued pull request on a branch `gh-readonly-queue/develop/...`, runs the required checks there and merges only on success; the head does not change, so its Review 1 and Review 2 stay valid.
- A head that must contain the current tip of develop before its merge (the ruleset's "up to date"): every merge into develop would force every other finished pull request to take develop in, which is a new head with a new Review 1 and Review 2 each (ADR-1153); far more costly.
- The hub checks the merge result itself before its merge: it would rebuild what the merge queue does - a branch of the merge result, a dispatch of `check` on it, the wait, one merge at a time - with its own state on the hub; more code, the same effect, and a person's merge would still pass unchecked.

The chosen option is not applied since the owner's order of 2026-12-21 (ADR-1921 correction): no ruleset of `develop` requires the queue or a status check (for the light checks changed by the amendment of 2026-12-27), and the decisions below only keep the dormant `merge_group` trigger of the light workflows.

## 3. Decision

1. `platform-pr-check.yml` names the event `merge_group` (`types: [checks_requested]`, `branches: [develop]`); its job runs for a queue run of develop (`startsWith(github.ref, 'refs/heads/gh-readonly-queue/develop/')`), and its fail-closed first step compares that branch with case, as the push case compares its branch (the dispatch case compares the head with the branch's tip).
2. `platform-static.yml` does not name the event.
   The gate dispatches it for a pull request only when the change touches its platform paths, so `static` cannot be a required check: the ruleset would block every pull request without such a run.
   A queue run of a check that is not required would gate nothing and only take a runner.
   Its job condition and first step stay the same as `platform-pr-check`'s (one pinned form for every light job), so they hold the queue case, which never fires there.
3. No other workflow may name `merge_group`; `tests/platform/test_ci_start_rule.py` keeps refusing it everywhere else (`QUEUE_FILES`, `QUEUE_TRIGGER`).
4. The canceller `ci-cancel.yml` runs on no push of `gh-readonly-queue/**`: the queue's run of `check` is keyed by its branch, and a canceller run of the queue's push would join that group and cancel it.
   Since the addendum "A push to develop, staging or main starts no canceller run" of [ADR-957](957-fewer-ci-runs-per-head.md) it runs on no push of exactly `develop`, `staging` or `main` either.
5. The rule "No CI before Review 1" holds unchanged: a pull request enters the queue only at its merge, after both reviews, and the queue run checks its merge result once.
   Since 2026-12-21 no queue is applied (ADR-1921 correction), so no pull request enters one.

## 4. Switching it on (withdrawn on 2026-12-21)

Withdrawn by the owner's order of 2026-12-21 (correction of [ADR-1921](1921-the-develop-merge-gate-requires-the-release-gates-light-jobs.md)): nobody carries out step 2 below, since a required status check or merge queue on `develop` also blocks a person's merge by hand.
Changed by its amendment of 2026-12-27 for the light checks alone: `runbooks/ci-rules/develop.json` requires their commit statuses, and step 2 with its queue is still not carried out.
The steps stay as the record of what was planned.

The merge queue is a setting of the ruleset of develop, which only a person with admin rights on the repository changes:

1. The merge of the hub (#1433, ADR-695) enqueues a finished pull request (GraphQL `enqueuePullRequest` with `expectedHeadOid` = the head it judged, or the asynchronous REST merge with `merge_action: merge_queue`), since GitHub refuses `PUT .../pulls/{n}/merge` with 405 on a base that requires a merge queue; a person merges with "Merge when ready".
2. Only then a person changes the ruleset of develop, which today requires no status check at all (its rules are deletion, non-fast-forward and pull request, squash only).
   The person adds the required status check `check` (of `platform-pr-check`, from GitHub Actions): without a required check the queue would merge without waiting for any run.
   The person turns on "Require merge queue": merge method squash (as today), "only merge non-failing pull requests", group size 1 to 5, and a check timeout of 30 minutes.
3. Until step 2 nothing changes: no merge queue exists, so no `merge_group` run starts.

## 5. Consequences

Withdrawn on 2026-12-21 by the owner's order (ADR-1921 correction): no merge queue of `develop` is applied, so the consequences below do not occur and no required check closes the gap.

- Each merge into develop waits for one run of `check` on its merge result (a few minutes); the queue batches up to five entries into one run.
- A queue run that fails removes the pull request from the queue and leaves develop as it was; the pull request's own head, checks and reviews stay as they were.
- The push run of develop after the merge checks the same commit again; it stays the release pull request's check (ADR-957).
- The gap that stays: `platform-static` (ruff and mypy) is not checked on the merge result, since its run is conditional and it is no required check (decision 2).
  A lint or type conflict between two pull requests that each pass alone - one renames a function, the other adds a call to the old name - can still turn `static` on develop red; the push run of develop shows it after the merge.
  Closing that gap needs `static` on every pull request and as a required check, a change of the gate and its pins that this decision leaves open.
