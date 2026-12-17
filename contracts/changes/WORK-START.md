# WORK-START – the hub's central admission of work and CI VM starts

Spec: `docs/platform/spec/03-api.md` section 6.1, `docs/platform/spec/13-work-vm.md` sections 2, 7 and 12.2a, `docs/platform/spec/05-runner.md` sections 3.7 and 3.8, `docs/platform/adr/1452-all-work-symmetric-across-eligible-runners.md` (amendment of 2026-12-17), `docs/platform/adr/1284-the-least-strained-device-first.md` (amendment of 2026-12-17).

- New device route `POST /v1/device/work-start` (`api/device-work-start.request.json`, `api/device-work-start.response.json`), right `device`.
  The body names the session, a ticket of 16 hex digits chosen by the runner, the cores (an offered size of the device's class) and the kind (`work` or `ci`), and the action `poll`, `refuse` or `close`.
  The answer is the ticket's state: `waiting`, `moving` (the hub asked to release the session to a device with room), `grant` (one physical check now) or `closed`.
  The hub derives the RAM from the device class and the cores; a body with any other field is refused.
- New table `hub.work_start` (migration `20261217193407_work_start_queue`): one row per ticket with its lease, its retry time and, while granted, its target.
  Open grants count in the device's occupancy and bookings.
- Runner behaviour (05-runner.md sections 3.7 and 3.8): a connected runner keeps no local queue for these starts, and the start of a session of a task goes back to the hub at its first `capacity_exhausted` instead of waiting up to 60 s on the device; a resume or login VM without room answers `timeout`, retryable.
- **Deploy order: the hub first, then the runners.**
  A runner of this version against an older hub gets `404` for the new route; it then answers the start with `workvm_unavailable`, retryable, so the hub goes first.
