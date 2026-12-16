# CI-LOGS – why a platform check failed: its failure tail for the task, the agent tool and the tab CI

Spec: `docs/platform/adr/080-test-runs-as-operations.md` (clarification of 2026-12-16), `docs/platform/spec/16-ci-runners.md` section 18.1, `docs/platform/spec/03-api.md` sections 6.1 and 8.1, `docs/platform/spec/06-web.md` section 5.4a.

- `events/objects.json#/$defs/body_ci_check`: the optional field `tail` (a text of at most 8192 characters, or null).
  A check that ended `failed`, `timed_out` or `error` with a job carries the last 8 KiB of the output of its one step, secrets masked by the runner before it seals the event (`agent_runner.ci.tail`); every other state carries null, an event of an older runner none.
  The hub stores no full log, as before (ADR-080 addendum of 2026-12-12); the tail is sealed with the workgroup key like the rest of the event.
  Fixture `fixtures/events/ci.check/valid/failed-with-tail.json`.
- New device route `GET /v1/device/tasks/{task}/ci?before&limit` (`api/device-task-ci.request.json`, `api/device-task-ci.response.json`, read resource `device.task.ci`, audit `read.device.task.ci`): the task's `ci.check` events newest first, in the form of the device pull, for the runner of a session that asks for them with the platform tool `get_task`.
  Right `device:wg`, as `GET /v1/device/tasks/{task}`.
  `GET /v1/device/pull` still never returns `ci.check`.
- Platform tool `get_task` (`mcp/objects.json#/$defs/input_get_task`, `output_get_task`): the optional input `ci` (`true`) adds `ci`, the task's newest CI runs with each check's state, exit code, job, log reference and failure tail; `ci_check` (`ck-<12 hex>`) narrows it to one check.
  A runner or guest of an older version refuses the input (`params_invalid`) or answers without `ci`.
- Audit `audit/ci.job.json` (and its copy in `outbox/objects.json`): the optional `check_id` (`ck-<12 hex>`) of an `ended` row is its log reference, the check whose `ci.check` event holds the failure tail.
  The runner leaves an optional key that is null out of a row (`cpus`, `job_id`, `check_id`): before, the `accepted` and `refused` rows named `cpus` as null and the hub refused them.
- **Deploy order: the hub first, then the runners (with the CI controller), then the guest image.**
  A runner of this version against an older hub gets `404` for the new route: `get_task` with `ci` answers `unavailable`, everything else is unchanged.
  A controller of this version against an older runner has its `ended` rows refused by the runner's CI area (`request_invalid`): update the runner before the controller on each device.
