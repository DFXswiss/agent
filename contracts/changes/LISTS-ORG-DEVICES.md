# The totals and filters of the device lists

Additive contract change (ADR-027 section 3) of two routes, so that a client shows a few devices with the hub's total instead of reading the whole list to count or to search it.

- `api/org-devices.request.json`: optional `retired`, `none` for the devices no platform operator retired and `only` for the retired ones; without it the list holds both, as before.
- `api/org-devices.response.json`: optional `total` on every page (a request with `before` or `limit`), the devices the filter leaves, counted in the statement of the rows.
  It does not depend on the cursor, but may change between two requests.
  The hub counts at most 10001 devices, so 10001 means more than 10000 (`maximum` 10001).
- `api/workgroup-device-candidates.request.json`: optional `search` (1 to 64 characters), the devices whose ID holds the text anywhere, capital and small letters alike.
  A device ID is no secret for the hub, so the hub searches: a chooser reads one page of matches and never the whole list.
- `api/workgroup-device-candidates.response.json`: optional `total` on every page, the devices the search leaves, counted as above.

Since #4444 the hub counts the `total` of both routes without `search` and without `device`, and the `outdated_total` of `GET /v1/workgroups/{wg}?outdated=`, in the background and stores it (`agent_hub.workgroups.totals`, KONZEPT E-101).
Between a change of the counted rows and its count, about two seconds, the `total` of both routes is absent, as from an older hub: a client shows no number then, never a zero.
The `outdated_total` is never absent: for that moment the hub counts it from the outdated VMs the request read, all of the workgroup's, since a web client of an earlier release leads to all of them by this number alone.
The rows and the stored total of an answer come from one snapshot of the database, so a total an answer names never contradicts its rows.
Whether there are more entries than an answer names never depends on the total: a page says it with `next_before`, and `GET /v1/workgroups/{wg}?outdated=` with the optional `outdated_more` (`api/workgroup-get.response.json`).
What a `search` finds, and the one `device`, the hub counts with the rows, for no job knows their text; such a page always names its `total`.

A request without `before` and `limit` answers as before, without `total`.
An older client works with a newer hub: it sends none of the new parameters and ignores the field.
A hub older than the parameter refuses `retired` and `search` with `400 request_invalid`, so the client's part follows the hub's.
