# Every action for every record

Owner decision of 2026-12-27: there is no primary subscription, every subscription of an owner is an equal record (ADR-1882, "Built: every action for every record (2026-12-29)").

- `PUT /v1/subscriptions/{id}`: new reason `own_sessions_device` of `409 conflict` (`common.json`, `reason`).
  It answers a write that would end the mark of a person's primary record and keep the own sessions as its use while an active device of the person does not announce `subscriptions.own`; nothing is stored.
- `POST /v1/orgs/{org}/subscription-transfers` takes the caller's primary `claude_subscription` record too.
  It becomes a further one of the organization, and its newest reading and used-up limits go with it, as those of a primary `openai_subscription` record do.

An older client shows the new reason as a conflict and goes on.
An older hub refuses the start of such a move with `400 request_invalid` at `/subscriptions` and stores nothing.
No runner takes part in either change.
