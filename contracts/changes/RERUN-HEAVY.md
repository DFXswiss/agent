# RERUN-HEAVY – no session re-runs a workflow run that did heavy work in the CI

The decision is [ADR-3800](../../docs/platform/adr/3800-re-run-of-workflow-runs-in-every-repository.md), amendment of 2026-12-31.

ADR-027 section 2 (additive, behind a device feature).
Heavy work never runs in the CI ([ADR-4554](../../docs/platform/adr/4554-no-workflow-runs-a-heavy-suite.md)), but the old runs of the removed workflows stay at GitHub, and a `github.rerun` of one started the work again.
Check H4d of the registration refuses it now, also for a run of the task's own pull request.

## Added

- Contract: `api/device-operations.response.json`, `rerun_target` `{refused}` of a rejection with `rights_denied`: the value `heavy_workflow`.
  - Only to a device whose runner announced the feature `rerun.heavy`: the parser of an older runner refuses a reason it does not know.
- Device feature: `rerun.heavy` (`agent_runner.sync.ws.FEATURES`, `agent_hub.device.features.RERUN_HEAVY`): the runner reads that reason.

## Hub

- `agent_hub.workflowruns.catalog.HEAVY` names the workflow files per repository, the one list of them.
- `agent_hub.operations.rerun` judges the repository and the workflow file of the facts the registration names already: no new statement and no request to GitHub.

## Runner

- `github.rerun_facts.SENTENCES` holds the sentence of the reason: run the touched test runs with `test.run` and enter their rows.
- The runner decides nothing and names the same facts as before.

## Fixtures

- `api/device-operations.response/valid/rerun-target-heavy.json`.

## Compatibility

- An older runner with this hub: it gets the same refusal without a reason and reads the general sentence.
  For a heavy run of the task's own that sentence is wrong until the runner is updated: it says that the run is not of the task's pull request and that an admin re-runs it.
- A runner before `rerun_target` ([ADR-3800](ADR-3800.md)) names no facts, so the hub cannot tell the workflow and its own task's runs pass as before.
- This runner with an older hub: the hub refuses no heavy run of the task's own, as before.
- No guest needs the change: the parameters of `github.rerun` are unchanged.
- The largest announcement is 75 tokens, within the bound of 80 (`agent_hub.device.features.MAX_FEATURES`).
