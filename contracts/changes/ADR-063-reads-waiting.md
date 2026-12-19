# A read never waits for the audit lock – contract changes

[ADR-063](../../docs/platform/adr/063-audit-completeness-and-volume.md) section 3, amendment of 2026-12-18; [ADR-1191](../../docs/platform/adr/1191-every-hub-api-call-answers-within-100-ms.md); ADR-027 section 3 (additive: every message that was valid stays valid).

## Browser API

Producer: the hub; consumer: the web client and the agent tool.

- `api/org-audit-verify.response.json` (`GET /v1/orgs/{org}/audit/verify`):
  - optional `reads_waiting {waiting, more, oldest_at}`: the first rows of reads that are committed but still wait for their place in the chain because a writer held the audit lock (`hub.audit_read_wait`, `agent_hub.audit.readwait.status`): how many wait now, counted up to 10,000 (`more` true when more wait), and the read time of the oldest of them (null when none waits).
  - They are no part of `head`, `unverified` or `state` until the read log's sweeper appends them.
  - Like `head`, the field covers the whole chain of the hub, the reads of every organization: a count and a time, no row and no organization of another.
  - Every hub of this change sends the field; a client that does not know it keeps reading the answer as before.
  - Fixtures: `valid/reads-waiting.json`, `invalid/reads-waiting-negative.json`.
