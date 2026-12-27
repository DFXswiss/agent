# ADR-2915: The state of the light checks on the page of the pull request

Status: Accepted (2026-12-26), on the owner's order of 2026-12-26.
It extends [ADR-2111](2111-dispatched-runs-report-a-commit-status.md) to every repository whose light checks the hub starts.

- [KONZEPT](../KONZEPT.md): [E-54](../KONZEPT.md#e-54), [E-66](../KONZEPT.md#e-66), [E-67](../KONZEPT.md#e-67), [E-93](../KONZEPT.md#e-93)
- Deviates from DESIGN.md: no
- Summary: The hub writes one commit status, `agent/light-checks`, on the head of every open pull request whose light checks it starts.
  It says why the checks wait, that they run, or how they ended, and links the run.
  Nothing that judges the checks of a head reads it.

(Numbered after its pull request, `adr/README.md`.)

## Context

- The hub starts the light checks after Review 1 with `workflow_dispatch`, and GitHub never lists the check runs of such a run among the checks of a pull request (ADR-2111).
  So a page said "All checks have passed" while its checks had not started, ran or were red.
- ADR-2111 let the workflows of this repository report a commit status themselves; other repositories allow their workflows no status outside their release gate.

## Decision

1. The job `prflow.ci_status` (`agent_hub.prflow.cistatus`) writes the commit status `agent/light-checks` every 15 s for the heads whose state changed.
   A commit status and no check run: GitHub lists every status of the head on the page, while a check run an App creates lands in a check suite of its own choice, which GitHub need not show there.
2. It covers every open pull request on the ordinary route of a listed, coordinated repository whose light checks the hub starts, never one from a fork and never a repository whose light checks the platform runs itself.
3. Without a run it is `pending` with the true reason and links the page of the pull request on agent.dfx.swiss; with a run it is `pending` with "runs" and links exactly that run.
   Ended, it is `success` only when the newest run of every light workflow succeeded, `failure` when one failed or ran out of time, and `error` when one was cancelled or ended without a result.
   A run that skipped every job ran nothing, so it decides only for a workflow without any other run on the head.
4. It belongs to exactly its commit, so a push starts again at "waits for Review 1".
   No result of the checks is ever carried over; where the hub carries Review 1 to a later head (ADR-1525) the entry says so, and that head still needs its own run.
5. The runs come from the hub's mirror of GitHub's deliveries (ADR-2032), so a run a person starts by hand shows in the same entry, and nothing polls GitHub.
   A head whose light checks all ran for the events of the pull request gets no entry: GitHub lists those runs itself.
   A start names a branch, so one sent for the head before may run on the next one, where it is refused; the first run of a workflow within two minutes of such a start is left out unless it succeeded or the workflow ran on the head before.
   A run by hand that comes before that refused run in those two minutes is left out in its place.
   None is left out that was run again, or after a run of its workflow that succeeded on the head, so no failure hides behind a green run, and a start that surely started no run (never sent, or refused by GitHub for good) leaves none out; any other failed one may have reached GitHub.
   With several light workflows only the first refusal of a start is recorded, so there it is sure only when nothing was sent.
6. It is no check of the head.
   Auto-merge, the merge executor, the approval gate, the release page and the Ready checks leave it out like `agent/hub`, `hub.core_pull.ci` does not count it, and it moves no `changed_at`.
   The rollup of the mirror (`agent_hub.ghmirror.ci`) does not count it either, so both witnesses of a head's checks still agree and answer without GitHub.
   GitHub itself counts it: its word on the merge says `unstable` while the entry waits or is red.
   The fact `mergeable` of auto-merge and the merge executor therefore also takes `unstable`, only where every other check and status of the head passed (`checks.only_hub_statuses_open`).
   No rule may require it.
7. No feature switch of its own, on the owner's rule; it runs where the switches of the start and of the mirror are on.

## Consequences

- About four GitHub requests per head, at most 60 a minute; a failed one is tried again after 30 s, doubled up to 15 min.
  One sent without a usable answer may show on the page, so the job keeps it as posted when it is the first of its head or says "runs", and corrects it later.
- `hub.core_head_light` keeps the last entry of each head; what started a run the job reads from `hub.gh_workflow_run` (`event`, #2801).
- A runner or a command line tool older than this change counts the entry as a check until it is updated: a head whose checks have not passed yet reads as pending there, one whose checks passed reads as before.

## Alternatives

- A status from the workflows of each repository: it says nothing before the run starts, and the rules of other repositories forbid it.
- A check run of the App: see decision 1.
- Asking GitHub for the runs of each head: a request per head and minute, while the deliveries already arrive.
