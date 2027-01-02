# AGENT-ACTS-VIEW – what a person's agents with full access made for production

[ADR-5312](../../docs/platform/adr/5312-the-approval-of-production-is-open-to-the-full-access-agent.md) section 12.
Additive: no answer gets a field a client did not ask for, and there is no new route, audit action, error code or feature.

- `api/approval-passkeys-list.request.json`: the query `agent_acts=true`.
- `api/approval-passkeys-list.response.json`: `agent_acts`, only in the answer to that query.
  It names the deploy targets bound to the caller's active agents with full access (`devices`), the release approvals those agents gave (`approvals`) and the deploy signature entries they stored (`signatures`), each row with its `agent_id`, newest first, at most 50 of a kind, with `devices_more`, `approvals_more` and `signatures_more`.
  Only rows of the caller's own agents that are active with the generation the row names; a later page names every list empty.
- Any other value of the query is `400 request_invalid` at `/agent_acts`.
- An agent that sends the query is active with full access; any other agent is `403 forbidden`.
- The route keeps its read audit, its right and its maximum response time.
- Mixed versions: an older hub answers no `agent_acts`, and the web client then shows that the list could not be loaded, with a retry; an older client never sends the query.
- Deploy order: the hub first, then the web client.
- Fixtures: `fixtures/api/approval-passkeys-list.request/` (`agent-acts`, `agent-acts-other`), `.response/` (`agent-acts`, `agent-acts-without-agent`).
