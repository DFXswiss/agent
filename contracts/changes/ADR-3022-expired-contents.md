# The hub names the contents that are no longer stored

Additive change of four answers of the hub and one live frame ([ADR-3022](../../docs/platform/adr/3022-what-the-hub-stops-keeping.md) points 3 and 7).
Parameters and results of reads go 14 days after the end of their operation, the tool, hook and read records of a session 14 days after they were stored, and a page must say so instead of showing nothing.

- `api/objects.json` `operation_row`: optional `expired_contents`, null or `{removed_at, parts}` with `parts` of `params` and `result`.
  `GET /v1/operations/{id}` and `GET /v1/tasks/{task}/operations` name it; the live `operation` frame and the answers to a device leave it out.
- `api/task-get.response.json` and `api/session-get.response.json`: optional `contents_expired_before`, the time of the newest removed tool record of the task or the session, null while none was removed.
- `ws/sse/contents_removed.json`: the live frame `contents_removed` `{org_id, wg_id, removed: [{id, parts, at}]}`, sent after each commit of a removal, so an open page shows the same values at once.

All three carry what the hub stored with the removal (`hub.contents_removed`), never what it will remove or what another cleanup took.
An older client ignores the two fields and the frame and shows a missing part as not available.
