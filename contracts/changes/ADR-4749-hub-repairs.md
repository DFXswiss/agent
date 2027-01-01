# ADR-4749 – an agent with full access counts as its person in four places of the hub

No form changes: no field, code or status is new, and every request and answer keeps its schema.
What changes is who gets which answer.
An agent with full access is one its user connected, or the user's hosted orchestrator; the agent of a session keeps its limits, and a revoked agent is `401 key_revoked` as before.

- `POST /v1/tasks` with `release_review`: such an agent starts the review with its user's grant.
  Before, every agent was `403 mode_needs_instruction`; now only the agent of a session is.
  Without a live grant of the user it is `403 forbidden` with the reason `no_grant`, as for the user.
- `GET /v1/sessions/{session}/orchestrator`: such an agent of the task owner gets the answer the owner's browser gets.
  Before, it was `403 forbidden`; `POST` on the same path is unchanged.
- The condition `actor` of an automation rule and the actions that name the actor: a change made by such an agent has its user as the actor.
  Before, it had nobody, so `person` was false and `nobody` true.
- `GET /v1/community`, `GET /v1/community/messages`, `DELETE /v1/community/messages/{id}` and `PUT /v1/community/read`: `joined`, `last_read_seq`, `unread` and `posted` are the person's, the same for the user and each such agent.
  Before, every own-identity agent had its own, and its messages were unread for its user.
  The routes that need a member (`409 community_not_member`) take the membership of the person.
  The key, the key request and the authorship of a message stay the agent's own.
- `fixtures/api/community-messages-list.response/valid/reader.json`: `unread` is 2 in place of 3, because the message of the reader's own agent no longer counts.

Rollout: the hub alone, without a migration.
A client needs no change; a text that says an agent's change has no person as its actor has to follow.
