# The children of a listed session are counted up to 101

ADR-027 section 3.

- `api/task-sessions.response.json`: `children` of `GET /v1/tasks/{task}/sessions` is at most 101, which means that many or more; it was exact before.
  `total` with `parent` stays the count of these sessions up to 10001, and the pages with `parent` list all of them.
- Fixtures: `invalid/children-beyond-the-count.json`.

## Compatibility

- A client that shows `children` as an exact figure names 101 sessions where there are more; it reads 101 as "that many or more".
