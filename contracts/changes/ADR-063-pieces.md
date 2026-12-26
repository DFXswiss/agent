# One audit row names every accepted piece of an upload – contract changes

[ADR-063](../../docs/platform/adr/063-audit-completeness-and-volume.md) section 1, amendment of 2026-12-25; [ADR-1191](../../docs/platform/adr/1191-every-hub-api-call-answers-within-100-ms.md); ADR-027 section 3 (additive: every message that was valid stays valid).

## Audit details

Producer: the hub; consumer: the readers of the audit log (the web client and the agent tool).

- `audit/request.write.json`, for the accepted pieces of one object (`PUT .../chunks/{index}` of a checkpoint and of an attachment):
  - optional `pieces` (how many positions), `positions` (which, `0-15,17`), `requests` (how many requests), `until` (the time of the last one) and `repeated` (which position came again and how often, `3x2,7x1`).
  - Fixtures: `valid/pieces.json`, `invalid/positions-not-ranges.json`.
- `audit/request.refused.json`: optional `piece`, the position of a refused piece as the request named it (text, because a malformed one is refused too).
  - Fixtures: `valid/piece.json`, `invalid/piece-number.json`.
- `audit/session.context_refused.json`: optional `piece`, the position of a chunk refused for a quota (a number).
  - Fixtures: `valid/piece.json`, `invalid/piece-negative.json`.
- Rows written before stay valid: every new field is optional.
