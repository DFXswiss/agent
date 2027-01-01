# ADR-5092 – the model list of an organization is a stored result

Change of how `GET /v1/orgs/{org}/models` gets its answer, with one optional field (KONZEPT E-101, ADR-5092, pull request #5092).

- `api/org-models.response.json`: the hub no longer computes the list while it answers.
  A job computes it for every organization and each of its active human members and stores it; the request checks the right and reads the stored row.
- Added, optional: `computed_at`, the time of that computation, or null.
  An older client ignores it, and a hub of an older release does not name it.
- While no list of the last five minutes is stored for the caller, `computed_at` is null, `models` and `withheld` are empty and `default` is the caller's stored default.
  That is the answer right after a deploy, after a restore and for a new member, until the job's first pass over that person.
- Every other field is as before, with `unpinned` and with the switch `multi_agent` on and off.
- A state the list names may be up to about 70 s old, a few seconds after a change of the caller's own settings or records.
- `PUT /v1/tasks/{task}/model` and `POST /v1/tasks` are unchanged: they decide from the data itself, never from the stored list.
