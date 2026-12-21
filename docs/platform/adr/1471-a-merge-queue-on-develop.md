# ADR-1471: A merge queue on `develop`

Status: Accepted (2026-12-17; the owner decided the merge queue, this ADR prepares the repository, and the owner switches the ruleset on).
Amends [ADR-695](695-auto-merge-per-task-and-pull-request.md) (the hub orders no direct merge on a base with a merge queue) and [ADR-1458](1458-a-merge-queue-checks-every-merge-into-develop.md) in three points of its sections 4 and 5.
In section 4 step 1 the merge that enqueues is the hub's own merge of P6 of ADR-1316, never the device's.
In section 4 step 2 the queue and its required check are a ruleset of their own, which can be disabled without touching the existing ruleset of `develop`.
In sections 4 and 5 the queue takes one entry at a time without batching, with a check timeout of 15 minutes.
The workflow side - the trigger `merge_group` of `platform-pr-check`, the light jobs' condition and first step, and the canceller that leaves the queue's branches alone - is ADR-1458's, which reached `develop` first; sections 1 and 2 only restate it.

- [KONZEPT](../KONZEPT.md): [E-76](../KONZEPT.md#e-76), [E-88](../KONZEPT.md#e-88), [E-60](../KONZEPT.md#e-60)
- Deviates from DESIGN.md: no
- Summary: Where a ruleset of `develop` requires GitHub's merge queue, the queue merges one pull request at a time, and only after the required check `check` passed on the merge result of `develop` with that pull request.
  The workflows are ready for it through ADR-1458; this ADR adds that the hub orders no merge call that GitHub would refuse, and fixes the queue's settings.
  The owner switches the ruleset on with one command (section 5) and off with another.

(Numbered after its pull request, `adr/README.md`.)

## Owner decision of 2026-12-17

David May, an owner of this repository, decided on 2026-12-17, after the analysis of task #1654 was explained to him, among the items of that analysis a merge queue on `develop`.
His words: "macht das alles sinn? falls ja dann go".

## Context

- In the 30 days up to 2026-12-16, 50 pull requests had to repair `develop` (about 4 % of the merges); the median lead time of a pull request was 4.7 hours (task #1654).
- Every merge into `develop` requires the light checks on the pull request's head (ADR-902, [ADR-1153](1153-a-merge-never-waives-review-2-or-its-fixes.md) decision 10), but nothing checks the merge result with the pull requests merged before it.
  Two pull requests that are green alone can leave `develop` red together, and the next pull requests then repair it.
- The ruleset of `develop` (`develop`, ID 21100948) requires a pull request and allows only a squash; it requires no status check.
  The hub requires `check` of `platform-pr-check` itself (`lifecycle.required_workflows` of `.github/pr-guard.json`).
- GitHub's merge queue builds the merge result on a branch of its own, `gh-readonly-queue/develop/pr-<n>-<sha>`, sends the event `merge_group` to the workflows there, and merges into `develop` only when every check the ruleset requires passed on that branch.
  GitHub sends `merge_group` only where a ruleset of the base requires a merge queue.
- Today the hub decides auto-merge and the watching device carries out its merge call with the merge account (`PUT /repos/{r}/pulls/{n}/merge`, ADR-695 §10).
  The hub carries out merges itself only once it holds a write credential (work package P6 of [ADR-1316](1316-hub-work-runs-only-on-the-hub.md); the owner decided D-1 for it on 2026-12-18, and [ADR-1660](1660-merge-requests-merge-grants-and-one-merge-executor.md) section 4 enqueues).

## Decision

### 1. The required light check runs on the merge result (ADR-1458)

- `platform-pr-check.yml` names the trigger `merge_group` (type `checks_requested`, `branches: [develop]`); its job `check` runs for a queue branch of `develop` (`startsWith(github.ref, 'refs/heads/gh-readonly-queue/develop/')`), and its fail-closed first step accepts only such a branch, compared in bash with case.
  GitHub sends that event only for the queue of `develop`, so no merge group of another base starts a run, and the required check stays missing there instead of skipped.
- A merge group is no CI before Review 1: only a pull request whose head already passed Review 1, Review 2 and its light checks enters the queue, so ADR-902's hold stays as it is.
- The release build checks of the web client run in every merge group run, like in a push run of `develop`: the merge result is the commit `develop` gets.
- `platform-static.yml` names no `merge_group` trigger: its check `static` is no required check, the queue waits only for required checks, and the push run of `develop` checks the merged commit anyway; it keeps the same job condition and first step as `platform-pr-check`.
  Changed by [ADR-1921](1921-the-develop-merge-gate-requires-the-release-gates-light-jobs.md): `static` is a required check now, so `platform-static.yml` names the same `merge_group` trigger, and the queue's ruleset of section 5 requires `check` and `static`.
- The concurrency group stays `platform-pr-check-${{ github.ref }}`: the ref of a merge group is its own queue branch, so each queue entry has a group of its own.

### 2. The cancellers leave the queue alone (ADR-1458)

- GitHub creates a branch for each queue entry, and a push of that branch would start `ci-cancel.yml`, whose job `platform-pr-check` would join the group of the queue's run and could cancel it.
- So the push trigger of `ci-cancel.yml` ignores the queue's branches: `!gh-readonly-queue/**` in its `branches`.
- Since the addendum "A push to develop, staging or main starts no canceller run" of [ADR-957](957-fewer-ci-runs-per-head.md) it ignores exactly `develop`, `staging` and `main` as well: `branches: ["**", "!develop", "!staging", "!main", "!gh-readonly-queue/**"]`.

### 3. The hub orders no direct merge on a queued base

- GitHub refuses a direct merge call on a base whose ruleset requires a merge queue.
  The device has no other call for the hub's merge, so every attempt would be refused, counted against the head and, after three, would stop the link.
- `agent_hub.automerge.rules.methods.allowed` therefore reads a rule of type `merge_queue` on the base as "no method": the hub orders no attempt, and the pull request waits with the existing reason `merge_method`.
  `merge_method` comes after every condition about the head (only a link's own `approvals`, `named_checks` and `quiet_time` come after it), so the hub's other steps for the head stay as they are, and the platform shows the pull request waiting with that reason.
  A person then puts the finished pull request into the queue ("Merge when ready", or `gh pr merge <n> --squash`).
- No new reason, route, table, migration or runner version: the hub's rules read (`GET /repos/{r}/rules/branches/{base}`) already brings the rule.
- `github.merge` of a session calls the same merge call on the device; GitHub refuses it on such a base, and the operation reports GitHub's refusal.
- The hub enqueues by itself (`enqueuePullRequest` with `expectedHeadOid`) once it carries out merges itself (P6 of ADR-1316, D-1 decided on 2026-12-18; the executor of ADR-1660 section 4).
  Building it on the device now would add coordination to the device, which E-88 forbids.

### 4. What stays

- Every rule of **Merge** and **Auto-merge** in CONTRIBUTING.md holds for the pull request's head before it enters the queue.
- The approval gate's `agent/approval` is no required status check of `develop`, so the queue does not wait for it; a ruleset that required it would also need its run on the merge group's commit, which the gate does not post.
- The release pull requests (`develop` -> `staging`, `staging` -> `main`) target bases without a merge queue and keep their flow.
- The queue merges with a squash, the one method the ruleset of `develop` allows.

### 5. The owner's step

The order:

1. A person merges this pull request into `develop` (it changes the hub's merge rules and is in no auto-merge class).
2. The owner creates the ruleset below (an action on GitHub that needs the owner's explicit yes).
3. The next finished pull request goes into the queue with "Merge when ready"; its run of `check` on `gh-readonly-queue/develop/...` shows that the queue works.

The owner creates the ruleset of step 2 only when ADR-1458 section 4 step 1 holds: once the hub's merge enqueues the pull requests it merges by itself.
That merge is the hub's own merge of P6 of [ADR-1316](1316-hub-work-runs-only-on-the-hub.md), with the one App of DFX Agent through the hub's shared credential provider (D-1, settled by the owner on 2026-12-19, ADR-1660 sections 4 and 7), since the device never enqueues (section 3, E-88).
The queue is a ruleset of its own, not a change of the existing ruleset of `develop` (ID 21100948, which ADR-1458 section 4 step 2 named): disabling it leaves that ruleset as it is.
Should the ruleset be on earlier, section 3 keeps the hub from merge calls GitHub would refuse, and those pull requests wait for a person's "Merge when ready".

The command, with an admin's `gh` login:

```sh
gh api --method POST repos/DFXswiss/agent/rulesets --input - <<'JSON'
{
  "name": "develop merge queue",
  "target": "branch",
  "enforcement": "active",
  "conditions": {"ref_name": {"include": ["refs/heads/develop"], "exclude": []}},
  "rules": [
    {
      "type": "merge_queue",
      "parameters": {
        "merge_method": "SQUASH",
        "grouping_strategy": "ALLGREEN",
        "max_entries_to_build": 1,
        "min_entries_to_merge": 1,
        "max_entries_to_merge": 1,
        "min_entries_to_merge_wait_minutes": 0,
        "check_response_timeout_minutes": 15
      }
    },
    {
      "type": "required_status_checks",
      "parameters": {
        "strict_required_status_checks_policy": false,
        "do_not_enforce_on_create": false,
        "required_status_checks": [{"context": "check", "integration_id": 15368}]
      }
    }
  ]
}
JSON
```

- `max_entries_to_build`, `min_entries_to_merge` and `max_entries_to_merge` of 1: one entry at a time, no batching (this replaces the group size of 1 to 5 of ADR-1458 section 4).
- The 15 minutes of `check_response_timeout_minutes` cover the 7-minute limit of `check` on `merge_group` and time waiting for a runner (replacing the 30 minutes of ADR-1458 section 4).
- `integration_id` 15368 is GitHub Actions, so only the workflow's check run satisfies `check`.
- `check` is then also required on the head of every pull request into `develop`, which ADR-902 and the hub already require.
- Changed by [ADR-1921](1921-the-develop-merge-gate-requires-the-release-gates-light-jobs.md): the ruleset requires `static` beside `check` (both on `merge_group`); ADR-1921 gives the full ruleset.

The same in the web: Settings -> Rules -> Rulesets -> New ruleset -> New branch ruleset.
Name `develop merge queue`, enforcement status Active, target branches: Add target -> Include by pattern `develop`.
Rules: "Require merge queue" with merge method Squash and merge, build concurrency 1, minimum group size 1, maximum group size 1, wait time to meet minimum group size 0 minutes, "Require all queue entries to pass required checks", status check timeout 15 minutes.
Rules: "Require status checks to pass" -> Add checks -> `check` with the source GitHub Actions; then Create.

Switching it off keeps the ruleset and its history (its ID from `gh api repos/DFXswiss/agent/rulesets`):

```sh
gh api --method PUT repos/DFXswiss/agent/rulesets/<id> -f enforcement=disabled
```

In the web: the ruleset -> Enforcement status Disabled -> Save changes.
With the ruleset disabled, GitHub sends no `merge_group`, the rules read brings no `merge_queue`, and the hub merges finished pull requests in a class directly again.

## Consequences

- `develop` gets only merge results whose `check` passed, one at a time; a pull request that would break `develop` with the ones before it leaves the queue instead.
- A pull request waits for one run of `check` (a few minutes) in the queue after it is finished.
- The pull requests the hub merges by their class (ADR-1276) wait for a person's "Merge when ready" while the queue is on, until the hub's executor of ADR-1660 runs with the shared credential provider and enqueues them (P6).
- The push run of `develop` checks the merged commit again; removing that second run is a later, separate change.

## Alternatives considered

- **Batching** (several entries per group): faster under load, but a red group hides which pull request broke it; the owner's item names no batching.
- **A bypass of the queue for the merge account**: the hub's merges would keep their speed, but they would skip the check of the merge result, which this decision is about.
- **The device enqueues the hub's merge**: forbidden by E-88 ([ADR-1316](1316-hub-work-runs-only-on-the-hub.md)); the hub enqueues itself (ADR-1660 section 4).
- **`static` as a second required check**: the gate starts it only for its paths, so a pull request without them could never enter the queue.
  Changed by [ADR-1921](1921-the-develop-merge-gate-requires-the-release-gates-light-jobs.md): the gate now starts `static` for every pull request and the branch rule of develop requires it, and `platform-static.yml` runs on `merge_group`, so `static` is the queue's second required check.
