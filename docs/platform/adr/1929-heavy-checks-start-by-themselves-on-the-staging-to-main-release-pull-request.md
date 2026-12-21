# ADR-1929: The CI controller starts the heavy checks by itself on the release pull request `staging` -> `main`

Status: Accepted (2026-12-21, the owner's decision of that day); amends [ADR-889](889-one-ci-start-rule.md) rule 4 and [ADR-902](902-no-ci-before-review-1.md) ("heavy suites only by hand") for the checks of the platform CI controller on exactly one kind of head; [ADR-863](863-heavy-suites-only-by-manual-start.md) and the GitHub workflows of this repository stay as they are.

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
   `/agent-ci run <head sha> [<check> ...]` keeps working on every head; on a release head whose heavy checks run already it starts nothing twice, and a command that names a check whose run ended `error` - or, after a restart, a heavy check whatever its end - runs it again under a new key.
7. **Draft.**
   A draft without the label `ci` still starts nothing (ADR-889 rule 1); the release pull requests the release automation opens are no drafts.
8. **Log.**
   Each such head logs `ci.release_heavy number=<n> sha=<head> checks=<k>` once per acceptance (`k`: the heavy checks queued or running, 0 after a restart that restored their ends); the head's audit row stays `accepted` with reason `release_rule`.

## Consequences

- The release pull request `staging` -> `main` of a repository with the rule `release=staging>main` shows its heavy checks without anybody's command, and DFX Deployment can rely on them as the CI gate before the production deploy.
- A heavy check that fails because of the platform (`error`) is run again by a person's command, as before; the controller retries no heavy check by itself.
- The rule is code of the CI controller on the runner devices, which still decides its starts there ([KONZEPT E-76](../KONZEPT.md#e-76), [runner-logic-inventory.md](../runner-logic-inventory.md)); moving the controller's decisions to the hub moves this one with them.
- It takes effect with the release of the controller that carries it; nothing changes in the configuration.
- DFXswiss/agent's own GitHub workflows keep ADR-863 and [ADR-1065](1065-a38-test-and-review-protocol.md) section 11: its heavy suites on the staging head still start by hand through `release suites`.
