# ADR-4552: No heavy check runs in the CI, on no order either

Status: Accepted (2026-12-30, the owner's decision of that day).
It supersedes the start rule of [ADR-1929](1929-heavy-checks-start-by-themselves-on-the-staging-to-main-release-pull-request.md): its section "Decision" and its amendment of 2026-12-28; its amendment of 2026-12-30 on the handover stays for light checks.
It amends [ADR-889](889-one-ci-start-rule.md) rule 4 and [ADR-902](902-no-ci-before-review-1.md) (a heavy check of the platform by a person's command).

- [KONZEPT](../KONZEPT.md): [E-59](../KONZEPT.md#e-59)
- Deviates from DESIGN.md: no
- Summary: The platform's CI controller, the one of a device and the one of the hub, starts light checks only: a heavy check of `.agent/ci.json` is started by nothing, not by a release head, a comment, the platform's start of checks or a rerun, in every repository.
  Heavy results come from outside the CI as rows of a repository's lists, and the only thing the CI may do with them is to check those rows.

(Numbered after its pull request, `adr/README.md`.)

## Context

On 2026-12-30 every new head of the release pull request DFXswiss/backend#7169 started `test`, `coverage`, `projection` and `flow` by itself, up to 16 cores each, and each further merge into `staging` threw the unfinished runs away and started them again.
Nobody had ordered one: the rule of ADR-1929 did it (audit `ci.job` `accepted`, reason `release_rule`).
The rules of that repository say the opposite, and its release gate already reads the rows of its two lists.

The owner decided on 2026-12-30 that the CI runs no heavy check at all, whoever asks for one.
What the CI may still do is judge the recorded results of the heavy runs against the rules for them.

## Decision

1. **No start.**
   A controller takes only the light checks of the base's `.agent/ci.json` onto a head.
   Each of the two has one place for it: the controller of a device `Controller._accept`, the controller of the hub ([ADR-1316](1316-hub-work-runs-only-on-the-hub.md) P11a) `cicontrol.definition.parse`, which leaves a heavy check out as it reads the file.
   That place holds for every way to a check: the head itself, a release rule, the comment `/agent-ci run`, a start through the hub, a rerun, the retry schedule and what an earlier controller left in the ledger.
2. **No order.**
   A comment command that names no light check starts nothing; without names it is dropped with `reason=no_heavy_checks`.
   A start through the hub names at least one check (`400 request_invalid` otherwise), and one that names a heavy check ends `refused` with `unknown_check`, whichever controller leads.
   Where the hub's kept facts of the head name the check heavy, the hub refuses the start itself with that reason and stores nothing, a rerun as well; a session's rerun is refused `not_ended`.
   The facts are the ones the hub keeps for point 4, so this asks GitHub for nothing.
   No role passes over this, an admin of the organization neither.
3. **What still runs ends.**
   A heavy check an earlier controller started, queued or left waiting for its retry ends with the first poll of the new one: it is cancelled, and its status says "stopped: heavy checks never run in the CI".
   When the hub takes over from a device instead, it takes nothing of that device's queue: it reads the definition itself, knows no heavy check and posts `agent/ci` from the light checks, so it neither goes on with a heavy check nor waits for one.
4. **The merge gate counts none.**
   A status of a heavy check is neither required nor counted, whether it is green, red, pending or absent, in the gate of the devices and in the one of the hub.
   The hub's facts of a pull request leave it out as well where the platform runs the light checks, so a status an earlier controller left on a release head does not hold the release.
   They read which checks are heavy at the tip of the base branch, as the controller does ([ADR-3826](3826-the-hub-judges-the-database-change-notice.md)), never at the base GitHub records for the pull request, which stays behind the branch.
   So a check the base made light counts and starts, and one it made heavy no longer counts and is refused, as soon as the push to the base has the facts built again.
   A tip or a definition that does not read makes no check heavy.
   A controller that reports check runs ([ADR-871](871-agent-dfx-swiss-the-only-approval-authority.md) section 10) leaves check runs there; the build of the facts leaves those out too, but only a run of the platform's own App ([ADR-4550](4550-the-ci-controllers-checks-show-as-running.md), "What the hub reads").
   A run of the same name from another App, or from one it does not name, counts like any other.
   The aggregate `agent/ci` an earlier controller left red or pending is posted anew from the light checks alone; on a base that defines heavy checks alone nothing posts it anew, so there both gates leave it out.
   The facts also keep which checks the base's definition names heavy, and by that the stored CI of the pull request, a workgroup's constraint on green checks and the checks a link names leave the same statuses out: they are read in a database transaction, where the definition is not at hand and no request asks GitHub for it.
   While the facts of exactly that head do not name a check heavy, because they are not built yet or the definition did not read, its status counts like any other.
   They leave out statuses alone: the hub's stored checks do not say which App posted a check run, so a check run of a heavy check still counts there.
   A light check, a context the definition does not name and `heavy test rows` always count.
   The stored CI of a listed branch leaves nothing out, also at a commit that is the head of a pull request: a branch has no base that names a check heavy.
   A link that names a heavy check as required does not wait for it, since it never runs; a check run of that name on the head still counts for the link, a failed one holds it.
   What a merge needs of a heavy test is the repository's check of its rows: the check `heavy test rows` where a pull request owes rows, and the release gate, which reads both lists (topic `tests`).
5. **The file still knows the kind.**
   `.agent/ci.json` may name a check `heavy`, so that a file from before this decision stays valid; it then describes a check that never runs.
   A check without a `kind` is heavy as before, so a forgotten kind starts nothing.
   `DFXswiss/agent` names only its light check there.
6. **Where the heavy runs are.**
   They run outside the CI: the hub's measuring run every night ([ADR-2852](2852-the-hub-measures-develop-every-night.md)) and a run in a test VM whose rows the repository's script enters.
   [The order of the runs](https://github.com/DFXswiss/agent/blob/develop/images/harness/topics/run-order.md) holds for them unchanged.

## Consequences

- A release needs nobody to start a check: the rows of the measuring run, each within the last 72 hours and green, are what its gate reads.
  A row that is red, too old or missing is renewed with a run outside the CI, and the gate reads it again.
- A light check of a release head starts as before.
- The switch of the platform's start of checks (`ci_start_action`) stays as it is; the section on a pull request's page starts light checks.
- The hub sends no schedule for heavy checks (`ci_retry.heavy`); the contract keeps the field optional for older hubs.
- **Mixed versions:** the rule holds only once every CI controller from before this change is stopped or upgraded.
  Such a controller starts the heavy checks of a release head and those a comment names, and it takes a start or rerun of the hub that names one; without the schedule it only retries none.
  The hub keeps such a start from it where its facts name the check heavy; where they are missing, and for a start stored before, the old controller still runs the check.

## Rejected

- To take the release rule out of the one repository's controller entry: the next entry would bring it back, and a comment would still start every heavy check.
- To keep the start by a person's command: the owner forbids it, and a command that costs hours of 16 cores says nothing the rows do not say.
- To refuse a `.agent/ci.json` that names a heavy check: every pull request of such a repository would stop at an invalid file, also the one that corrects it.
