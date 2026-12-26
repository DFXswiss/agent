# The total and a filter of an organization's device list

Additive contract change (ADR-027 section 3) of one route, so that a client shows a few devices with the hub's total instead of reading the whole list to count it.

- `api/org-devices.request.json`: optional `retired`, `none` for the devices no platform operator retired and `only` for the retired ones; without it the list holds both, as before.
- `api/org-devices.response.json`: optional `total` on every page (a request with `before` or `limit`), the devices the filter leaves, the same on every page and counted in the statement of the rows.
  The hub counts at most 10001 devices, so 10001 means more than 10000 (`maximum` 10001).

A request without `before` and `limit` answers as before, without `total`.
An older client works with a newer hub: it sends none of the new parameters and ignores the field.
A hub older than the parameter refuses `retired` with `400 request_invalid`, so the client's part follows the hub's.
