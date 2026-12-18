# ADR-1191 – contract changes (the model access decisions after the answer)

Additive contract change (ADR-027 section 3) of the rule that every hub call answers within 100 ms (ADR-1191
section 4, "accept and return"): the calls that decide the model access of live sessions again
(`PUT /v1/me/settings`, `PUT /v1/tasks/{task}/model`, `POST /v1/tasks/{task}/model-consent`, the stores and removals
of a model access record and the outbox facts of a model access) keep the open decision in their transaction, and the
hub makes it right after the answer (`agent_hub.models.pending`, hub migration `20261218193348_access_pending`).
No new route, no new audit action, no new error code; the answers of those calls are unchanged.

- `api/me.response.json`: optional `access_decisions` `{pending, oldest_requested_at, failed}` - how many decisions
  concerning the user's live sessions are still open (the user's own changes, a device's write of the user's record,
  a device's report on the user's session), the time of the oldest one's change (null while none is open) and how
  many of them failed and wait for their next try.
  For a user with a platform role it also carries `platform` with the same three fields for the decisions after the
  readings of the platform's token files, which concern no single person.
  The hub always sends it; an older client reads past it, and an older hub sends none.
- Fixtures: `api/me.response/valid/{access-decisions,access-decisions-platform}.json`,
  `invalid/access-decisions-missing-pending.json`.
