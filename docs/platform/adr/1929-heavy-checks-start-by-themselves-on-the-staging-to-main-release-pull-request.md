# ADR-1929: The CI controller starts the heavy checks by itself on the release pull request `staging` -> `main`

Status: Superseded (2026-12-30) by [ADR-4552](4552-no-heavy-check-runs-in-the-ci.md): no heavy check runs in the CI, neither by itself nor on an order; only the amendment "a check goes on over a restart of the runner" stays, for light checks.
Accepted before (2026-12-21, the owner's decision of that day); amended [ADR-889](889-one-ci-start-rule.md) rule 4 and [ADR-902](902-no-ci-before-review-1.md) ("heavy suites only by hand") for the checks of the platform CI controller on exactly one kind of head; [ADR-863](863-heavy-suites-only-by-manual-start.md) and the GitHub workflows of this repository stay as they are.
Changed by [ADR-2559](2559-releases-need-fresh-results-of-the-heavy-tests.md): the rule never serves `DFXswiss/agent`; its controller entry does not name `release=staging>main`.
Amended 2026-12-28 (section "Amendment: a heavy check a restart cut runs again once"): point 2 and the second consequence no longer hold for a check a restart of the runner cut.
Amended 2026-12-30 (section "Amendment: a check goes on over a restart of the runner"): a restart hands the checks over, and one it still cuts runs again each time.
Amended 2026-12-30 (section "Amendment: no heavy check runs again by itself"): the repetition of heavy checks of the two amendments before is withdrawn; point 2 and the second consequence hold again without exception.

- [KONZEPT](../KONZEPT.md): [E-59](../KONZEPT.md#e-59)
- Deviates from DESIGN.md: no
- Summary: When the release pull request `staging` -> `main` of a repository the CI controller serves gets a new head, the controller queues every heavy check of the base's `.agent/ci.json` on that head by itself, once, as if a person had commented `/agent-ci run <head sha>`.
  Their statuses `agent/<name>` and the aggregate `agent/ci` are the full CI gate before production.
  Everything else of the start rule stays.

(Numbered after its pull request, `adr/README.md`.)

## Context

The owner, 2026-12-21, for the release flow of the repositories the platform CI serves (for example DFXswiss/backend): "merge develop -> staging (freezes the release) -> full CI on the platform -> merge staging -> main".
The full CI is the set of heavy checks of the base's `.agent/ci.json` (for DFXswiss/backend `test`, `coverage`, `projection` and `flow`).
Under ADR-889 rule 4 and ADR-902 a heavy check of the controller starts only on a person's command `/agent-ci run <head sha>`.
So far that run was started by hand on a build host, and a command an AI account posted was ignored, because the command counts only from a person's account (runbook [ci-controller.md](../runbooks/ci-controller.md) §11).
The owner decided that the controller starts these checks by itself on that one kind of head.

## Decision

1. **Which heads.**
   The head of an open pull request that the repository's release rule `staging` -> `main` serves (`attribution.release_attribution`: the repository's own branch `staging`, no fork, into `main`, whoever opened it) starts every heavy check of the base's definition (`main`'s `.agent/ci.json`).
   The controller keeps the pair as `RELEASE_HEAVY` in `src/agent_runner/ci/controller.py` and marks such a head `Head.release_heavy` when it accepts it.
   No other head starts a heavy check by itself: not the release pull request `develop` -> `staging`, not one of another release rule, not a feature pull request, not a fork's `staging`.
2. **Once per head.**
   Each heavy check gets one run per head.
   A check that has a run on the head is not queued again, whatever its end.
   Such a run is no person's command (`Run.ordered` stays false), so a restarted controller restores its end from the ledger (`ended`) as ended and does not start it again (`_new_run`, `Run.restored`); a `failure` stays a `failure`.
3. **A newer head supersedes.**
   A new head of the release pull request (a further merge into `staging`) ends every check of the older head at once (`superseded`, ADR-889 rule 5) and starts every heavy check on the new head.
4. **No hold.**
   The head of a release rule is not held for a Review 1 comment (unchanged), so the heavy checks start as soon as a CI VM of their size is free; the release pull requests take the room first (`priority_of`, ADR-817).
5. **Statuses and merge gate.**
   Each heavy check posts its own `agent/<name>` in every setting of `statuses`, and `agent/ci` counts it, as for a check a command started.
   The merge gate requires a heavy check that ran, so a red or pending heavy check blocks the merge of the release pull request.
6. **The manual start is unchanged.**
   `/agent-ci run <head sha> [<check> ...]` keeps working on every head; on a release head whose heavy checks run already it starts nothing twice, and a command that names a check whose run ended `error` or `cancelled`, a heavy check whose run ended `failure` - or, after a restart, a heavy check whatever its end - runs it again under a new key.
7. **Draft.**
   The heavy checks of point 1 are queued like the light checks: only while the release pull request is no draft or carries the label `ci` (ADR-889 rule 1).
   A draft without the label starts none of them by itself: a queued one waits ("waiting for the label ci or ready for review"), a running one is stopped and starts again under a new key once the pull request leaves draft or gets the label.
   A person's command on such a draft starts exactly the checks it names, as on every other pull request.
   The release pull requests the release automation opens are no drafts.
8. **Log.**
   Each such head logs `ci.release_heavy number=<n> sha=<head> checks=<k>` once per start of the controller, when the release rule first queues its heavy checks: at its acceptance, or, for a head accepted as a draft without the label `ci`, on the poll that finds it no draft or labelled (`k`: the heavy checks queued or running, 0 after a restart that restored their ends).
   The head's audit row stays `accepted` with reason `release_rule`.

## Consequences

- The release pull request `staging` -> `main` of a repository with the rule `release=staging>main` shows its heavy checks without anybody's command, and DFX Deployment can rely on them as the CI gate before the production deploy.
- A heavy check that fails because of the platform (`error`) is run again by a person's command, as before; the controller retries no heavy check by itself.
- The rule is code of the CI controller on the runner devices, which still decides its starts there ([runner-logic-inventory.md](../runner-logic-inventory.md), item EE-02); moving the controller's decisions to the hub (WP-20) moves this one with them.
  It is a narrow exception of the owner to [KONZEPT E-76](../KONZEPT.md#e-76), by the order of 2026-12-21 to implement it in the controller, recorded in E-76 and [E-59](../KONZEPT.md#e-59); it permits no other rule on a device.
- It takes effect with the release of the controller that carries it; nothing changes in the configuration.
- DFXswiss/agent's own GitHub workflows keep ADR-863 and [ADR-1065](1065-a38-test-and-review-protocol.md) section 11: its heavy suites on the staging head still start by hand through `release suites`.
  Changed by [ADR-2559](2559-releases-need-fresh-results-of-the-heavy-tests.md): `release suites` is removed, and no heavy suite runs for a release on the staging head.
- The rule holds for every repository whose controller entry names `release=staging>main`, DFXswiss/agent included: once a person switches its platform CI on with the entry of runbook [ci-controller.md](../runbooks/ci-controller.md) section 10, its heavy platform checks `platform`, `legacy` and `web` start by themselves on the head of its release pull request `staging` -> `main`, and only there.
  That is the full CI before production the owner decided, so it counts against the CI budget of ADR-1065 section 11 like a person's start of `release suites`; an entry without `release=staging>main` keeps the manual start on every head.
  Changed by [ADR-2559](2559-releases-need-fresh-results-of-the-heavy-tests.md): `DFXswiss/agent` is no longer included; its entry never names `release=staging>main`, and its heavy platform checks start only on a person's command.

## Amendment: a heavy check a restart cut runs again once

2026-12-28, by the task owner's order of that day to repair it.

Context: a restart of the runner ends every check, and the controller marks it `error` (`runner_restarted`).
On 2026-12-28 this ended heavy checks of the release pull request DFXswiss/backend#7169 several times, and the times of the cuts follow the releases of the platform of that day.
Nothing started them again, so the release stood still although no test had failed.

Decision:

1. A heavy check that ended `error` with `runner_restarted` runs again by itself, once, on the same head, under a new key.
   This holds for every heavy check the controller started, by the rule of this ADR or by a person's command.
2. Its status says so: `pending` "retry 2/2 after runner_restarted", and after a second cut `error` "... after 2 attempts".
3. The hub decides it ([KONZEPT E-76](../KONZEPT.md#e-76)): the object `heavy` of `ci_retry` names the runs and the reasons (`agent_hub.capacity.ci_retry`, contracts/changes/CI-RETRY.md); the controller only carries it out.
4. Every other end of a heavy check stays as it was: a `failure` is a result, and an `error` with another reason waits for a person's command.

Rejected: a restart that waits for the running checks.
The VM of a check may live for 90 minutes, a drain lasts at most 20 ([ADR-3021](3021-a-restart-never-throws-away-a-test-run.md)), so every release of the platform would wait for the longest check, and a crash or a reboot would cut the checks all the same.

## Amendment: a check goes on over a restart of the runner

2026-12-30, by the task owner's order of that day to repair it; replaces "once" in points 1 and 2 of the amendment of 2026-12-28.

Context: on 2026-12-30 the runner of one device restarted twice within twelve minutes.
The restarts cut `coverage` after 40 minutes and `projection` after 11 minutes on DFXswiss/backend#7169, and the light check `hook-tests` of DFXswiss/tools#235.
A check of up to 45 minutes never ends while its runner restarts more often than that, and one more run is used up by the next restart.

Decision:

1. A restart of the runner hands its checks over to the next runner; this decides D-14 of [spec 16](../spec/16-ci-runners.md) for the checks of §18 as takeover.
   A running check goes on in its VM, under the same `check_id`, with its time limit and its VM's life counted over the restart.
2. A check of which nothing ran yet starts in the next runner once that has judged the VMs left over and has read its first device state, an ended one keeps its result, and one placed on another device is followed at the hub again.
   A device that runs a check of another device's controller takes it up the same way, and reports its end.
3. What this needs lies sealed in `<runner home>/run-files`, like the records of a test run ([ADR-3021](3021-a-restart-never-throws-away-a-test-run.md)); it names no output and no credential in clear.
4. Only a check that did not outlive the restart ends `error` (`runner_restarted`): the device rebooted, its VM or its job is gone, or its VM never answered the next runner.
   A check whose time ran out meanwhile is asked once, as long as its VM is still there: a job that ended in time keeps its result, one that still runs is `timed_out`.
   After an outage longer than the life of the VM the VM may be deleted before that, and the check ends `runner_restarted`.
   A check its controller cancelled ends `cancelled` in every one of these cases, so nothing runs it again.
   A check handed to the hub whose placement was not kept has its ticket settled there before it runs again.
   It runs here only when the hub answers that no device claimed it; a refusal or the time that passed proves nothing.
   A record that cannot be written changes nothing for the check; it then ends with its runner as before.
5. The hub's schedule runs such a check again by itself, light or heavy, each time.
   `uncounted` of `ci_retry` names the reasons that use up no run, so a restart never takes a run from a check that has a real fault, and no number of restarts leaves a check in a final `error`.
6. A controller that does not know `uncounted` counts every run, as before; the handover needs no newer controller, because the runner answers it as if it had never restarted.

Rejected:

- A drain that waits for the checks, for the reasons above.
- More runs in `heavy`: any number is used up by enough restarts, and it also repeats real faults more often.
- An endless repetition of every reason: a VM that is lost each time is a fault that must show.

## Amendment: no heavy check runs again by itself

2026-12-30, by the owner's rule of that day: heavy checks are forbidden in the CI, which may only check that the documentation of the heavy runs meets the criteria.

Context: what must not run in the CI must not be repeated there either.

Decision:

1. The hub sends no `heavy` in `ci_retry`, so no controller runs a heavy check again by itself, whatever ended it.
   This withdraws points 1 to 3 of the amendment of 2026-12-28 and the word "heavy" in point 5 of the amendment before this one.
2. A heavy check that a restart cut stays `error` (`runner_restarted`).
3. A light check that a restart cut runs again each time, as decided before.
4. The handover over a restart stays for every check of the runner: it goes on with a run and starts none a second time.
5. The field `heavy` stays optional in the contract, and a controller still carries out the one an older hub sends.

This amendment does not change which heavy checks start in the first place.
