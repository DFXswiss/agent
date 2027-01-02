# ADR-5092 – the model list of an organization is a stored result

Change of how `GET /v1/orgs/{org}/models` gets its answer, with one optional field and one new stream frame (KONZEPT E-101 and E-105, ADR-5092, pull request #5092).
Additive changes (ADR-027 section 3).

- `api/org-models.response.json`: the hub no longer computes the list while it answers.
  A job computes it for every organization and each of its active human members and stores it; the request checks the right and reads the stored row.
- Added, optional: `computed_at`, the time of that computation, or null.
  An older client ignores it, and a hub of an older release does not name it.
- While no list of the last five minutes is stored for the caller, `computed_at` is null, `models` and `withheld` are empty and `default` is the caller's stored default.
  That is the answer right after a deploy, after a restore and for a new member, until the job's first pass over that person.
- Every other field is as before, with `unpinned` and with the switch `multi_agent` on and off.
- A state the list names follows the committed write that changes it within about a second: the write wakes the job, which stores the list anew.
  A state that ends with the passing of time is stored anew at the moment it names; the one input without an event of its own, the one way an event is lost and what bounds each delay are named in ADR-5092, decision 13.
- `PUT /v1/tasks/{task}/model` and `POST /v1/tasks` are unchanged: they decide from the data itself, never from the stored list.
- `ws/sse/org_models.json`: the new frame `org_models` of `GET /v1/stream`, `{org_id, computed_at}` ([KONZEPT E-105](../../docs/platform/KONZEPT.md#e-105)).
  The job sends it after the commit of a stored list that is the person's first of the organization, says something else than the one before, or takes the place of one too old to be answered.
  It goes to the user channel of that person alone and names no model: the client reads `GET /v1/orgs/{org}/models` again.
  A list computed again with the same content sends no frame; a client that does not know the frame reads past it.
- No new error code.
- Fixtures: `fixtures/ws/sse/frame/{valid/org-models.json,invalid/org-models-names-a-model.json}` and `fixtures/ws/sse/org_models/{valid/basic.json,invalid/missing-org.json,invalid/names-a-model.json}`.

Rollout: the hub and the web client; no runner or guest change.
