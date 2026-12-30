# ADR-943: The release pull request within seconds of a merge

Status: Accepted (2026-12-11); amends [ADR-758](758-three-environments-each-follows-its-branch.md) (how the release
automation reads the branches) and [ADR-889](889-one-ci-start-rule.md) (the serialization of `auto-release-pr`)

- [KONZEPT](../KONZEPT.md): [E-59](../KONZEPT.md#e-59)
- Deviates from DESIGN.md: no
- Summary: `.github/workflows/auto-release-pr.yaml` checks out nothing: it fetches only the commit graph of the branches (`git fetch --filter=tree:0`, about one second instead of 16 to 23) and takes the ancestry script from the pushed commit.
  Each branch has its own concurrency group (`auto-release-pr-<ref>`), so a run of staging neither waits behind a run of develop nor is replaced by one.
  A run that finds the release pull request opened by the other branch's run in the same seconds passes.
  The wait for a GitHub-hosted runner stays.

(Numbered after its pull request, `adr/README.md`.)

## Context

The owner, 2026-12-11: after a merge into staging (or develop) the next release pull request must appear at once, not
after minutes.
Measured on the merge of #926 into staging (13:53:03 UTC): the run was created at 13:53:06, its job
started at 13:54:28, the checkout took 17 s, the decision step 5 s, and #942 (staging -> main) was created at 13:54:50.
The other runs of that day show the same parts: 3 s from the push to the run; a wait for a runner of 3 s on an idle
pool and up to 631 s while the organization's shared pool was full; 16 to 23 s of checkout with the full history and
all files in every run; 1 to 5 s for the decision.
A run of develop that was in progress made a run of staging wait in
the one group `auto-release-pr` (34 s, then a second wait for a runner), and every newer push to develop replaced a
waiting run.

## Decision

1. **No checkout.**
   The step runs `git init`, fetches `refs/heads/*` without trees and files (`--filter=tree:0`: the
   commit graph is all that `scripts/release-ancestry.sh` and the commit count read) and writes the ancestry script of
   the pushed commit (`git show <sha>:scripts/release-ancestry.sh`, its tree and blob fetched on demand) to the
   runner's temporary directory.
   The job uses no action.
2. **One group per branch**: `auto-release-pr-${{ github.ref }}`, `cancel-in-progress: false`.
   A run in progress is
   never cancelled; a newer run of the same branch replaces the one that waits there, and the newest run decides.
3. **Parallel runs.**
   Every run still looks at both pairs, so the runs of develop and staging may open the same pair
   at the same time.
   GitHub keeps one open pull request per pair and refuses the second `gh pr create`; the run then
   looks again and passes when the pull request is open.
   Any other failure fails the run after the other pair.

## Consequences

- The job takes a few seconds once it has a runner; the time from a merge to the release pull request is the wait
  for a runner plus about five seconds.
- The wait for a GitHub-hosted runner stays: GitHub Actions has no job priority, and a smaller label (`ubuntu-slim`)
  draws from the same concurrency limit of the organization (20 jobs, ADR-817).
  Paid or larger runners are excluded
  (ADR-817, option e).
  Opening the release
  pull request from the platform on GitHub's push webhook would avoid that wait, but the release automation's author
  (`github-actions[bot]`, required by `platform-release-source.yml`) and the CI controller's polling without webhooks
  are decisions of their own; this ADR does not change them.
- The fetch carries no credential: it works while the repository is public.
  A private repository would need the
  workflow token in the fetch.
- Who may merge into `main` does not change (ADR-758).

## Addendum: the release source check starts with the release pull request

GitHub holds the `pull_request` run of a pull request the workflow token opened until a person approves it, so the `opened` run of `release source branch` waited, and without a newer commit no result stood on the head until a person marked the draft ready for review, which started the check once more.
So the job dispatches `platform-release-source.yml` on the head branch with the number of each release pull request it opened; the workflow token may start a dispatch, with the permission `actions: write`.
A dispatch that fails fails the run, after the other pair, and the run names how to start the check by hand.
The dispatched run reads the facts of the pull request fresh from GitHub and judges nothing when a newer head replaced the commit it checks (the next addendum).
GitHub does not evaluate the check run of a `workflow_dispatch` run for a required check, even a green one on the head (GitHub's "Troubleshooting required status checks", section "Checks from some workflow jobs are not evaluated").
So the dispatched run posts its result in its last step as the commit status `release source branch` on the commit it checked: `success` only when every step before passed, `failure` otherwise, `error` when the run was cancelled.
The rulesets of `staging` and `main` require that context from GitHub Actions (integration 15368), which a status of the workflow token is, as for the status `release gate`; a `pull_request` run posts nothing for a head it judges and reports through its check run.
The job holds `statuses: write` for it besides `contents: read` and `pull-requests: read`.
This amends [ADR-2111](2111-dispatched-runs-report-a-commit-status.md) point 6 for this one status: its context is the required check's name on purpose, and the step is the pinned final step of ADR-2111, pinned in `tests/platform/dispatch_status.py`.
A status, like a check run, belongs to the commit; where a check run and a status of the required name both stand on a head, GitHub requires both to pass.
The check no longer runs on `ready_for_review`.
No action is added: the dispatch is one more `gh` call of the same step, and the step stays within its seconds.

Amended on 2026-12-28: the job also dispatches `platform-release-gate.yml` on `staging` for the pull request `staging` -> `main` it opened, for the same reason, and opens that pull request ready, not as a draft ([ADR-1821](1821-one-step-production-release-of-dfxswiss-agent.md) section 15).
Each of the two starts that fails fails the run, after both were tried, and the run names each start by hand.

## Addendum of 2026-12-29: a run for a replaced head is outdated, not failed

A merge into `develop` replaces the head of the open release pull request while the run of the head before it may still wait for a runner.
That run failed then: five times between 23:26 and 00:14 UTC in the night to 2026-12-29 (for example run 52415198498 on 6d6b01e6, #4115), and commits of `develop` looked red although nothing was wrong.
The owner's requirement of 2026-12-28 that outdated heads are cancelled automatically ([ADR-957](957-fewer-ci-runs-per-head.md)) holds for them too: such a run has no result, and it is not red.

1. When the head of the pull request is another commit that contains the one the run checks, the run is outdated: it checks out nothing, judges nothing and ends without a red result.
   It says so also when that pull request is merged or closed by then.
2. It posts the commit status `release source branch` as `pending` on its own, older head, on either event, and fails when it cannot post it.
   So its green check run never passes for a result: where a check run and a status of the required name both stand on a head, both must pass, and for the hub a `pending` status is not green.
   When that commit becomes the head of a release pull request again, the status holds the merge until a dispatched run judges it.
3. Every other refusal stays red: another base, head branch, repository or author, a dispatch on another branch, a pull request closed without a merge at the same head (one merged there: next addendum), an incomplete answer, and a head that does not contain the commit the run checks.

Rejected: a concurrency group that cancels the older run, because the hub and GitHub show a cancelled check run as red, and the group also cancelled runs of the current head (#1997, #2001).
Rejected: a skipped job or a green end alone, because GitHub takes both as passed for a required check.

## Addendum of 2026-12-30: a run for a merged pull request is not failed

A release pull request can be merged between the start of a run and its read of the facts.
That run failed then because the pull request was no longer open: #4323 was merged in the 4 seconds between the event of run 52519225109 on 297a0477 and its read, and a commit of `develop` looked red although nothing was wrong.

1. The first step also reads whether the pull request is merged.
   When it is merged at exactly the head the run checks and every other fact passed (base, head repository and branch, author, the branch of a dispatch), the run checks out nothing, judges nothing and ends without a red result.
2. It posts the commit status `release source branch` as `pending` on that head, on either event, and fails when it cannot post it, for the reason of point 2 of the addendum above.
3. A pull request closed without a merge stays red, and a merge excuses no other refusal.
