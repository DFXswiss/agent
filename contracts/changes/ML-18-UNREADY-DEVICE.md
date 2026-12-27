# ML-18-UNREADY-DEVICE – a device that can start no work VM asks for another one first

Spec: `docs/platform/spec/03-api.md` section 6.1, `docs/platform/spec/13-work-vm.md` section 2, ADR-2020 (package ML-18 of `docs/platform/runner-host-inventory.md`), rules E-76 and E-92.

- `POST /v1/device/work-start` (`api/device-work-start.request.json`): the `poll` of a start of the kind `work` gains the optional field `unready` (a new last branch of the request's `oneOf`, so every request valid before stays valid).
  It names why the session's device can start no new work VM now: `image` (no ready work image), `volume` (the volume of its slot homes is away) or `boundary` (its network boundary does not hold).
- While the switch `work_vm_anywhere` is on and the caller announced `work.placed`, the judgement of such a poll leaves the caller's device out as it leaves out a device that refused the ticket.
  - It is left out for as long as the ticket's polls name the field; a poll without it judges the device like every other again.
  - Where another device may take the start, it is placed there or waits for it as before.
  - Where no other device could ever take it, the ticket ends with the answer `closed`.
- Otherwise the hub answers such a poll like a `close`: no ticket opens, and a grant the caller holds for it goes back.
- On any other kind the field is `400 request_invalid`.
- No migration and no statement more on the route (ADR-1191).
- The runner sends the field only while its connection announced `work.placed`, which no runner does yet.
  Without it nothing changes: the hub is not asked, and the refusal keeps its code, its message and its wait for the volume.
  After `closed`, or a grant to this device, the runner's own checks answer as before.
- **Deploy order: the hub first, then the runners.**
  An older hub refuses the unknown field; an older runner never sends it.
  The runner part raises the runner version (`runner_raises/PR-3328.json`, kind `rule`); the minimum does not rise.
