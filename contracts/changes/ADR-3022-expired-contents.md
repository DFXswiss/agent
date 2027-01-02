# The hub names the contents that are no longer stored

Additive change of four answers of the hub ([ADR-3022](../../docs/platform/adr/3022-what-the-hub-stops-keeping.md) points 3 and 7).
Parameters and results of reads go 14 days after the end of their operation, the tool, hook and read records of a session 14 days after they were stored, and a page must say so instead of showing nothing.

- `api/objects.json` `operation_row`: optional `expired_contents`, null or `{kept_days, parts}` with `parts` of `params` and `result`.
  `GET /v1/operations/{id}` and `GET /v1/tasks/{task}/operations` name it; the live `operation` frame and the answers to a device leave it out.
- `api/task-get.response.json` and `api/session-get.response.json`: optional `contents_expired_before`, the time before which the records of the task's sessions or of the session are gone, null while it began later.

Both say what the hub removed, never what it will remove.
An older client ignores both fields and shows a missing part as not available.
