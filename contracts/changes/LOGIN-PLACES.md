# The hub decides which automatic sign-ins of a device run (2027-01-02) – contract changes

ADR-027 section 3: additive.

- New route `POST /v1/device/sign-in-places` (`api/device-sign-in-places.request.json`, `api/device-sign-in-places.response.json`): a device reports every automatic sign-in it holds and its free memory, and the hub answers which of them may run.
  A list of more than 5,000 sign-ins comes in several reports, each with the range it covers (`after`, `more`); the hub counts over the whole list.
- `api/requests-get.response.json`: optional `waits {since, place}` or null, for an automatic login that waits for free memory on its device.
- `ws/sse/objects.json` `data_device_response`: optional `place`, sent when the place of a waiting login changed, 0 once it waits no more.
  Such a frame announces no response, so its `seq` is the newest one there is, and 0 before the first.

The wait does not count against the 15 minutes of a request: its `expires_at` moves while it waits, and the 15 minutes begin when it runs.

**Order of the rollout**: the hub and its web client first, then the runners, as with every release.

- An older runner asks for no place and runs its sign-ins as before.
- A new runner at an older hub, which has no such route, ends an automatic sign-in with `upstream_error`; it never falls back to a number of its own.
- An older web client ignores `waits` and `place` and shows that the login waits for the device.
