# ML-18-UNREADY-DEVICE – a device that can start no work VM asks for another one first

Spec: `docs/platform/spec/03-api.md` section 6.1, `docs/platform/spec/13-work-vm.md` section 2, ADR-2020 (package ML-18 of `docs/platform/runner-host-inventory.md`), rules E-76 and E-92.

- `POST /v1/device/work-start` (`api/device-work-start.request.json`): the `poll` of a start of the kind `work` gains the optional field `unready` (the polls of that kind are a branch of the request's `oneOf` of their own, in which the field is optional, so every request valid before stays valid).
  It names why the session's device can start no new work VM now: `image` (no ready work image), `volume` (the volume of its slot homes is away) or `boundary` (its network boundary does not hold).
- While the switch `work_vm_anywhere` is on and the caller announced `work.placed`, the judgement of such a poll leaves the caller's device out as it leaves out a device that refused the ticket.
  - It is left out for as long as the ticket's polls name the field; a poll without it judges the device like every other again.
  - Where another device may take the start, it is placed there or waits for it as before.
  - Where no other device could ever take it, the ticket ends with the answer `closed`.
- Otherwise the hub answers such a poll like a `close`: no ticket opens, and a grant the caller holds for it goes back.
  - A placement whose VM has not started ends with it.
  - A ticket whose VM already started on a placement answers that placement, like every poll of such a closed ticket, so the session keeps a VM that runs when the switch goes off.
- On any other kind, and with `refuse` or `close`, the field is `400 request_invalid`, and so is an explicit `null` on every request.
- A poll left to the hub's worker (`poll_after_ms`) is judged with the `unready` of the ticket's newest poll, and keeps its place.
- No migration; only the poll answered like a `close` sends one read more, by the ticket's unique key (ADR-1191).
- The runner sends the field only while its connection announced `work.placed`, which every runner does since [ML-18-ANNOUNCED.md](ML-18-ANNOUNCED.md).
  Without it nothing changes: the hub is not asked, and the refusal keeps its code, its message and its wait for the volume.
  When the start gets no VM on another device, its ticket and its placement are ended and the runner's own checks answer: with the true reason, or with a start here by a new ticket if the device can start again.
  - This holds for `closed`, also after a placement that never started, for `impossible`, for a wait the hub or the queue's time ends, and for a grant to this device.
  - While the hub has not taken the end of that placement, a device that can start again refuses the start here, retryable, and names that reason.
  - A cancelled or withdrawn start, one whose VM was given up meanwhile, and one whose VM started elsewhere and was lost end as such.
- **Deploy order: the hub first, then the runners.**
  An older hub refuses the unknown field; an older runner never sends it.
  The runner part raises the runner version (`runner_raises/PR-3328.json`, kind `rule`); the minimum does not rise.
