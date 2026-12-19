# The read log's repeat rows wait for their place too – contract changes

[ADR-063](../../docs/platform/adr/063-audit-completeness-and-volume.md) section 3, amendment of 2026-12-19; [ADR-1191](../../docs/platform/adr/1191-every-hub-api-call-answers-within-100-ms.md); ADR-027 section 3 (no change of form: every message that was valid stays valid, and no new field).

## Browser API

Producer: the hub; consumer: the web client and the agent tool.

- `api/org-audit-verify.response.json` (`GET /v1/orgs/{org}/audit/verify`):
  - `reads_waiting` also counts the read log's `audit.repeat` rows that wait in `hub.audit_read_wait` for their place in the chain, beside the first rows of reads; `oldest_at` is the `at` of the oldest waiting row of either kind: a read's time, or for a repeat row the end of its window.
  - Only the field's description changes; its form, its bound of 10,000 and its fixtures stay as they are.
