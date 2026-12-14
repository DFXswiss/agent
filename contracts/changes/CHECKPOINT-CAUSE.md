# CHECKPOINT-CAUSE – contract changes

Additive.
On 2026-12-03 a guest answered eight context exports of a session `503 unavailable` and nothing named why;
resumed sessions stood `working` for hours while their agents waited at the input.

## Guest control API
- `guest/error.response.json`: `detail` may carry `cause`, a code that names why the request failed (the pattern of
  an error code).
  `detail` needs at least one of `pointers` and `cause` (before: `pointers` was required).
- `POST /v1/sessions/{id}/context/export` answers a failure that is not one of its refusals `503 unavailable` with
  `cause`: `file_changed`, `owner_unknown`, `out_of_memory` or the error number of a failed file operation
  (`enospc`, `emfile`, `eio`, ...).
  `POST /v1/contexts/{id}/stage` answers a staging root that is no directory with
  `cause` `stage_root_invalid`.
- `guest/session-control.request.json`: new action `end_turn`.
  The guest ends a `working` turn (journal `idle`, no key
  into the pane) only when the session waits for input - its conversation ends with a final answer and was quiet for a
  minute, the pane shows an input box and no running turn -, else `409 state_conflict`.
  An older guest would
  refuse the action `400 request_invalid`; the runner asks only a guest of this change (`guest_features.END_TURN`).
- A runner of this change logs the cause (`export_refused error=unavailable cause=...`; `unknown` from an older guest
  or for an error the guest does not name); an older runner reads past it and never sends `end_turn`.
- Guest change file: `src/agent_guest/contract_changes/CHECKPOINT-CAUSE.json`.
- Fixtures: `guest/error.response/{valid/cause.json, invalid/cause-not-a-code.json, invalid/empty-detail.json}`,
  `guest/session-control.request/valid/end-turn.json`.
