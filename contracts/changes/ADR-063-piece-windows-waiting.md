# Piece windows that are over but not written count as waiting – contract changes

[ADR-063](../../docs/platform/adr/063-audit-completeness-and-volume.md) section 1, amendment of 2026-12-25; ADR-027 section 3 (no change of form: every message that was valid stays valid, and no new field).

## Browser API

Producer: the hub; consumer: the web client and the agent tool.

- `api/org-audit-verify.response.json` (`GET /v1/orgs/{org}/audit/verify`):
  - `reads_waiting` also counts, as one row each, the windows of accepted pieces of an upload (`hub.audit_piece_window`) that are over and whose audit row is not written yet.
  - For such a window `oldest_at` takes the time of its earliest request, which is the `at` its row will have.
  - An open window is not over and is not counted.
  - When `more` is true, `oldest_at` describes only the rows and windows that were counted, so an older one may wait beyond them.
  - Only the field's description changes; its form, its bound of 10,000 and its fixtures stay as they are.
