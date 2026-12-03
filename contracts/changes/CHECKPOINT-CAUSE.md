# CHECKPOINT-CAUSE – contract changes

Additive. On 2026-12-03 a guest answered eight context exports of a session `503 unavailable` and the runner dropped the
checkpoint; nothing named why.

## Guest control API (`guest/error.response.json`)
- `detail` may carry `cause`, a code that names why the request failed (pattern of an error code). `detail` needs at
  least one of `pointers` and `cause` (before: `pointers` was required).
- `POST /v1/sessions/{id}/context/export` answers a failure that is not one of its refusals `503 unavailable` with
  `cause`: `transcript_changed`, `owner_unknown`, `stage_root_invalid`, `out_of_memory` or the error number of a failed
  file operation (`enospc`, `emfile`, `eio`, ...).
- A runner of this change logs the cause (`export_refused error=unavailable cause=...`, `unknown` from an older guest);
  an older runner reads past it.
- Guest change file: `src/agent_guest/contract_changes/CHECKPOINT-CAUSE.json`.
- Fixtures: `valid/cause.json`, `invalid/cause-not-a-code.json`, `invalid/empty-detail.json`.
