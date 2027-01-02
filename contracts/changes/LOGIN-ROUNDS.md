# A long list of automatic sign-ins is counted in one pass (2027-01-02) – contract changes

ADR-027 section 3: additive.

- `api/device-sign-in-places.response.json`: optional `places[].since`, `after` and `again`.
  A list of more than 5,000 sign-ins now comes in the order of the queue, by `since`; `after` names where the next report begins, and `again` asks for a new round at once.
- `api/device-sign-in-places.request.json`: optional `sign_ins[].refused` (`memory_low`), for a sign-in the hub admitted and the device did not start, and optional `running`, how many sign-ins the device runs in all reports of a long list.
  `after` is what the answer named, so its `kind` is optional.

**Order of the rollout**: the hub first, then the runners, as with every release.

- An older runner sends a list of up to 5,000 sign-ins as before and ignores the new fields.
  Of a longer list, which it orders by `id`, the hub decides each report by the order of the queue it knows.
- A new runner sends the new fields only when it has something to say with them: `running` for a list of several reports, `refused` for a sign-in it did not start.
