# CI-LOGS – why a platform check failed: its failure tail for the task, the agent tool and the tab CI

Spec: `docs/platform/adr/080-test-runs-as-operations.md` (clarification of 2026-12-16), `docs/platform/spec/16-ci-runners.md` section 18.1, `docs/platform/spec/03-api.md` sections 6.1 and 8.1, `docs/platform/spec/06-web.md` section 5.4a.

- `events/objects.json#/$defs/body_ci_check`: the optional field `tail` (a text of at most 8192 characters, or null).
  A check that ended `failed`, `timed_out` or `error` with a job carries the last 8 KiB of the output of its one step, secrets masked by the runner before it seals the event (`agent_runner.ci.tail`); every other event leaves the field out, as an event of an older runner does.
  The hub stores no full log, as before (ADR-080 addendum of 2026-12-12); the tail is sealed with the workgroup key like the rest of the event.
  Fixture `fixtures/events/ci.check/valid/failed-with-tail.json`.
- New device route `GET /v1/device/tasks/{task}/ci?before&limit` (`api/device-task-ci.request.json`, `api/device-task-ci.response.json`, read resource `device.task.ci`, audit `read.device.task.ci`): the task's `ci.check` events newest first, in the form of the device pull, for the runner of a session that asks for them with the platform tool `get_task`.
  Right `device:wg`, as `GET /v1/device/tasks/{task}`.
  `GET /v1/device/pull` still never returns `ci.check`.
- Platform tool `get_task` (`mcp/objects.json#/$defs/input_get_task`, `output_get_task`, `task_ci`, `task_ci_check`): the optional inputs `ci` (`true`), `ci_check` (`ck-<12 hex>`) and `ci_before` (the `next_before` of `ci`) add `ci`, one page of the task's `ci.check` events newest first in the hub's order, each with its run, position and body; `ci_check` keeps the events of that one check.
  A runner or guest of an older version refuses the inputs (`params_invalid`).
  The guest change `src/agent_guest/contract_changes/CI-LOGS.json` (HOT-23, ADR-491) gives the guest its new contract version; the runner needs no gate of it (`guest_features.Change`), because it adds `ci` only to a call that named one of the inputs, which a guest without the change refuses to send.
- Audit `audit/ci.job.json` (and its copy in `outbox/objects.json`): the optional `check_id` (`ck-<12 hex>`) of an `ended` row is its log reference, the check whose `ci.check` event holds the failure tail.
  The CI controller sends it only when the runner's CI area names the check in its answer to `result` (a CI area of this version), so no row is lost in any update order of runner and controller.
  The runner leaves an optional key that is null out of a row (`cpus`, `job_id`, `check_id`): before, the `accepted` and `refused` rows named `cpus` as null and the hub refused them.
- **Deploy order: the hub and the web client first, then the runners with their CI controllers in any order, then the guest image.**
  A runner of this version against an older hub gets `404` for the new route: `get_task` with `ci` answers `unavailable`, everything else is unchanged.
  An older hub refuses an `ended` row with `check_id` (its outbox item is rejected), and an older web client leaves out an event with `tail`: so the hub and the web go first.
