# The audit verification answers the stored result within 100 ms – contract changes

[ADR-1191](../../docs/platform/adr/1191-every-hub-api-call-answers-within-100-ms.md) section 4, ADR-027 section 3 (additive: every message that was valid stays valid).

## Browser API

Producer: the hub; consumer: the web client and the agent tool.

- `api/org-audit-verify.response.json` (`GET /v1/orgs/{org}/audit/verify`): the hub no longer recomputes the chain per request but answers what its job `audit.verify` verified and stored (`hub.audit_verify`, `agent_hub.audit.verification`).
  - optional `state` (`intact`, `pending`, `broken`, `broken_row`): the hub's one statement about the chain, which a client shows as it comes: `broken_row` when a row was found that does not verify (`broken_seq`), `broken` when the newest checkpoint does not hold, `pending` while rows of `head` are not verified yet, `intact` otherwise.
  - optional `verified {seq, hash, at}`: the last row the job verified (every row up to it verifies and links from `seq` 1) and the time of its newest step; `seq` 0, the empty hash and `at` null before its first step.
  - optional `unverified`: the number of rows of `head` after `verified`.
  - optional `broken_seq`: the first row the job found that does not verify, null when it found none.
  - optional `swept {started_at, seq}`: the newest complete verification of every row again from `seq` 1 (at most once a day), null before the first.
  - `ok` keeps its form and now says that the job found no row that does not verify and that the newest checkpoint holds; it no longer covers the rows of `unverified`, which the job verifies within seconds of their write.
  - Every hub of this change sends all five fields; a client that knows none of them keeps reading the answer as before.
  - Fixtures: `valid/stored.json`, `valid/before-first-step.json`, `valid/broken.json`, `invalid/verified-without-at.json`, `invalid/negative-unverified.json`, `invalid/unknown-state.json`.
- The web client's audit page shows `state` with its own text and colour, the row of `broken_seq` and the other fields as they come; without `state` (an older hub) it shows what `ok` says, as before.
- `agent-platform audit --org <org> --verify` passes the five fields on as the hub sent them (null when the hub sent none).
