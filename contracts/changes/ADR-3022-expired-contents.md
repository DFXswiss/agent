# An operation names the contents that are no longer stored

Additive change of two answers of the hub ([ADR-3022](../../docs/platform/adr/3022-what-the-hub-stops-keeping.md) point 7): the parameters and results of reads go 14 days after they were stored, and a page must say so instead of showing nothing.

- `api/objects.json` `operation_row`: optional `expired_contents`, null or `{kept_days, parts}` with `parts` of `params` and `result`.
  `GET /v1/operations/{id}` and `GET /v1/tasks/{task}/operations` name it; the live `operation` frame and the answers to a device leave it out.
- `api/task-operations.response.json`: optional `contents_expired_before`, the time before which such contents and the tool records of sessions are gone, null while the task has no operation that old.

An older client ignores both fields and shows a missing part as not available.
