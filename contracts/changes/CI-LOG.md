# CI-LOG – The full log of a platform CI check, page by page

Additive contract changes (ADR-027 section 3) of the full log of a check of the platform's own CI ([ADR-080](../../docs/platform/adr/080-test-runs-as-operations.md), addendum of 2026-12-29; [ADR-889](../../docs/platform/adr/889-one-ci-start-rule.md)).
The hub stores no log: the device that ran the check keeps the masked output, and the hub hands the pages a reader asks for on from its memory.
It works the same for a member with a local agent and for a session.

An older client never names a new route or argument.
An older runner ignores `ci_log_reads`, so a page only it could answer ends `no_answer` after a minute.
An older hub answers `404 not_found`: the agent tool shows it, and `get_task` answers `unavailable`.
Refusals use existing codes: `400 request_invalid` for the offset or a page that is no envelope for the read, `404 not_found` for a workgroup the caller does not read or a page the device was not asked for, `429 rate_limited` while 20 pages of the workgroup or 200 of all are open.

## Endpoints (`api/INDEX.json`, owner `CI-LOG`)

| Endpoint | Name | Right |
|---|---|---|
| `GET /v1/workgroups/{wg}/ci-logs/{job}` | `workgroup-ci-log` | wg:read |
| `GET /v1/device/workgroups/{wg}/ci-logs/{job}` | `device-workgroup-ci-log` | device:wg |
| `POST /v1/device/ci-logs` | `device-ci-log-post` | device:wg |

- `api/workgroup-ci-log.request.json` / `.response.json` and the same of `device-workgroup-ci-log`: query `offset` → `{id, state, org_id, sealed}`, the page sealed for the workgroup once `state` is `ready`.
- `api/device-ci-log-post.request.json` / `.response.json`: `{id, sealed}` → `{state}`; `sealed` null when the device keeps no log of the job.
- `api/device-state.response.json`: `ci_log_reads`, the pages the device is asked for, absent without one.
- `mcp/objects.json`: the arguments `ci_log` and `ci_log_offset` of `get_task` and `ci_log` of its answer.
- `common.json`: `job_id`.
- `enums/audit-actions.json`: `read.workgroup.ci_log` and `read.device.ci_log`.
- Fixtures: `valid` and `invalid` of every new request and response.
