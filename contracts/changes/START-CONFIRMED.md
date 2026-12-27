# START-CONFIRMED – a start that gets no VM goes on elsewhere, and a subagent may go to its parent's device

Additive change (ADR-027 section 3).
The owner's rules of intern#800: a session that was placed and does not start within a short time goes to another device, also a subagent, and every device is asked the same question, whoever's parent runs there.
[ADR-2928](../../docs/platform/adr/2928-a-device-takes-work-by-what-its-disk-really-holds.md), ADR-371 section 2, ADR-1774 gap V5 (a); `docs/platform/spec/03-api.md` sections 4.6.2 and 4.6.6, `docs/platform/spec/05-runner.md` section 13.

- Feature `start.confirmed` (`Agent-Features`): the runner opens a session in its new VM only after the hub took its `vm_ready`.
  When the hub answered `ignored` or `rejected` because it ended the session meanwhile, the start ends there and no program ever ran.
  When the answer does not tell it (`replayed`, or none within 10 s), the runner reads the session in `GET /v1/device/state`.
  No route, body or answer changes.
- The hub ends a start without a VM `failed` with the existing reason `stalled` after 120 s in `requested` or 300 s in `vm_assigning` when another device has room, only on a device that announced `start.confirmed`; on every device it does so after 600 s.
  A main session gets its next attempt at once, a subagent the next attempt of `SUBAGENT-RETRY`.
- Feature `subagent.beside`: the runner starts a child the hub placed on its parent's own device after the registration.
  `api/device-state.response.json`, `sessions[]`: such a child carries `child_prompts` (and `retry_of` for an attempt) without `parent_elsewhere`; only a device that announced the feature is sent one.
- `api/device-state.response.json`, `remote_children[].reason`: a waiting child names the reason of the scheduler's last judgment, an attempt as well, and none while no pass could judge it.
  Before, a waiting attempt always named `capacity_exhausted`.
- `api/device-state.response.json`, `refused_children`: also the children whose start the hub ended `stalled` before they worked.

Rollout: hub first, then the runners.
For a runner without `start.confirmed` the hub waits the 600 s, and to one without `subagent.beside` it sends no child of its own device's parents placed after the registration, as before.
A runner with both features towards an older hub meets neither: its `vm_ready` is answered as before.
