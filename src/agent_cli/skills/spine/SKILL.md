---
name: spine
description: >-
  Task spine: checklist, rounds, local checks, open work, and the one-step
  chain (allow / next / close-step / run). Attach before those commands.
---

# Spine

A session must exist. Attach this skill before creating tasks:

```bash
agent session register --id <session-id> --kind human|runner|other --skill spine
# or later:
agent session skill attach --id <session-id> --skill spine
```

Without spine, `task`, `checklist`, `round`, `check`, `work`, `allow`, `next`,
`close-step`, and `run` refuse.

Repeat `--skill` once per skill, for example `--skill spine --skill review-loop
--skill pr-review`. A registration without `--skill` attaches none. Registering
an existing session again adds the skills it is missing.

`agent session close` is final: a closed session cannot be registered again and
there is no reopen. Close a session only when no further work can come to it.

## One open step

The static script owns execution and progression. A model lane must not invoke
`agent run` to launch another lane, run tests, or perform GitHub operations.
Tests and lane starts in the workflow below are script responsibilities; models
return their implementation or review results. See
[DESIGN.md §19.1](../../../../DESIGN.md#191-responsibility-split).
Every vendor-lane start also requires `ai-accounts.json` to declare
`lane_execution`. The local harness's lane starter starts the command on that
external lane host; or a `delegate` declaration names one local foreground
operator command that runs each headless model lane elsewhere. Agent does not
mirror work itself; the operator command does the copy and transport. Missing,
invalid, or `remote` `lane_execution` fails closed; `--no-tmux` is not an
execution-device bypass. A `delegate` declaration satisfies the check for an
interactive start, which stays local and is never prefixed.
`lane_execution` gates provider execution on this device; recording an Agent
for a lane started elsewhere does not need it.

Model lanes never start monitors or wait/poll for checks, reviews, or CI. Return
the current result or blocker to the script; it observes events and informs a
lane when further work is useful.

`agent next`, `agent close-step`, and `agent run` are the spine. Do not skip
keys. Quality and logic of the same model-slot stage may be open together.
`close-step` applies chain guards, then writes via `checklist set`.

```bash
agent task create --session <session-id> --workflow implement|review|resolve-conflicts --title "…"
agent task models --id <uuid> --slot first|second|implementer --vendor <provider> --reason "<why>"
agent next --task <uuid>
agent close-step --task <uuid> --key session_registered --source script --evidence "session register"
agent run --task <uuid> [--dry-run] [--head SHA] [--cwd PATH] [--spec-file PATH] [--no-tmux]
agent allow --action claim-done|pr-ready|pr-create|task-done [--session ID] [--task <uuid>] [--draft true|false] [--json]
```

Once the draft pull request exists, attach it with `agent task pr --id <task-id> --repo <owner/name> --pr <number>`; the one-review path and queued gate findings read it from there.
Do not pass a branch name as `--ref` to `agent task create`: `agent task pr` refuses to replace a `ref` that is not a pull request number, so that task can never carry its pull request. Without one, a rejected gate queues nothing (`no pull request on this task: findings not queued`), the second-review `n_a` cannot check `one_review_authors`, and `agent small-change` has no base to measure against.
Each task pins the provider of model slots `first` and `second`, plus an optional `implementer`; `ai-accounts.json` supplies those defaults when the task is created. Change a slot explicitly with `agent task models`; the reason is recorded on the task. The change applies to later agent rows of that slot, and for a review slot (`first`, `second`) also to later gate rows; those rows require the new provider. Existing rows keep their recorded vendor. An `unavailable` review is recorded as `unavailable` before the switch.
After a verified human merge, close the attached task with `agent task close-from-pr --id <task-id>`, or close eligible tasks in one session with `agent task close-from-pr --session <session-id>`.

`run` git-pushes (no force) when `pushed` is open and measures mergeability when `mergeable` is open. Protected branches stay refused.

`allow` exits 0 when permitted, 2 when denied, 1 on usage errors.

## Checklist values

Keys are `pending`, `ja`, `nein`, `n_a`, or `unavailable`. `ja`, `n_a`, and
`unavailable` need `--evidence`. `unavailable` only on `review_1_quality`,
`review_1_logic`, `review_2_quality`, `review_2_logic`; it is not `n_a` and it
blocks `done`. Unavailable is not allowed for other keys.

`local_check_pass=ja` needs at least one `pass` or `skip` record from
`agent check record` on the same task. Checklist evidence alone, or a record on
another task, does not count. Check records count per `--name`: the latest
record of a name is its result, and a name whose latest result is `fail` blocks
`done`. A later `pass` under another name does not clear it; record the
corrected result under the same name.

Workflows `implement` and `review` carry the deviation keys. Without a
deviation, close `deviation_declared` and then `deviation_granted` as `n_a`
with evidence (source `human`). `nein` or `pending` on either key
blocks `done`. A real grant is written only with `agent checklist set --key
deviation_granted --status ja --source human --deviation-granted true
--granted-by <login> --actor-session <human-session-id> --evidence "…"`;
`close-step` cannot pass those flags.

## Task states

`gate-blocked` is a PR-lane outage. It is not enough for Ready:
`allow pr-ready` stays `pushing` / `pr-review`. Cannot mark `done` from
`gate-blocked`.

`superseded` is the terminal state for obsolete or never-started work. It is
not `failed`, does not require `spec_written` / `pushed`, and `session close`
treats it like `done` / `failed`. Cannot supersede a `done` task. Set it with
`agent task state <uuid> superseded`; do not invent missing gates to reach
`done`. Because `done` cannot become `superseded`, keep a task whose pull
request may still be replaced or closed unmerged in `pr-review` until the merge
is verified.

`merged` is the terminal state for a task whose attached pull request has a
verified human merge but whose remaining checklist evidence does not satisfy
`task-done`. Only `task close-from-pr` writes it.

`failed` stays proven failure. Do not reuse it for obsolete tasks.

## Workflow keys

Do not invent keys. Chains:

**implement:** `session_registered`, `spec_written`, `implementer_done`,
`reviewer_approved`, `local_check_pass`, `pushed`, `review_1_quality`,
`review_1_logic`, `review_2_quality`, `review_2_logic`, `contributing_ok`,
`deviation_declared`, `deviation_granted`

**review:** `session_registered`, `contributing_read`, `review_1_quality`,
`review_1_logic`, `review_2_quality`, `review_2_logic`, `coverage_ok`,
`handbook_ok`, `contributing_ok`, `deviation_declared`, `deviation_granted`

**resolve-conflicts:** `session_registered`, `conflicts_resolved`,
`reviewer_approved`, `local_check_pass`, `pushed`, `review_1_quality`,
`review_1_logic`, `review_2_quality`, `review_2_logic`, `mergeable`

Small direct changes may use the small route: `agent small-change --task <uuid>` measures the committed head against the attached pull request base and records `small` or `not-small` on the task. It requires local HEAD equal to the pull request head and accepts at most 30 changed lines in at most 3 files, with workflows, dependencies, infrastructure, migrations, security/money paths and `.github/small-change.json` exclusions kept out. Only after a `small` verdict at a sha may `implementer_done` or `reviewer_approved` take the evidence `small change at <sha>`, and `done` still needs that verdict at the head of the four PR gates, which stay required. On that route `done` comes only from `agent task close-from-pr`, which also requires the merged pull request's merge base to equal the measured one.

`done` still requires the workflow checklist and both summary sentences
(`agent task summary`). That ledger `task-done` / checklist close is not
Ready for review and not pull-request completion. `local_check_pass` and
inner `reviewer_approved` are not Ready for review. A draft plus local
tests is not done. See pr-review and CONTRIBUTING.md.

Draft publication timing is the central
[pull request lifecycle](../../../../docs/pull-request-lifecycle.md): before
any code is written, make the branch and one signed initial commit (empty is
allowed), push it and open the draft via `pr.open` (executor flow; `allow
pr-create` already permits draft). That early publication does
**not** close `local_check_pass`, `pushed`, or any test/review checklist key.
The checklist key `pushed` is final validated push bookkeeping after the
applicable measured checks for that step.

For A38 work, follow the central [A38 standard](../../../../docs/a38.md) and [guard guide](../../../../docs/a38-guard.md); this skill is only a pointer.

Locate these files with `agent skills path`.
