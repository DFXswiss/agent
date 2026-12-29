# ML-18 – the runner announces that it carries out placed work VMs

Spec: `docs/platform/runner-host-inventory.md` (package ML-18), `docs/platform/spec/13-work-vm.md` section 12.2d, `docs/platform/spec/03-api.md` section 6.1.

- Every runner of this release sends `work.placed` in `Agent-Features`, so `devices[].features` of `GET /v1/me/devices` names it.
  With it the largest valid announcement of a runner is 62 tokens; `agent_hub.device.features.MAX_FEATURES` and the `maxItems` of that list stay 64.
- No route, table, migration or column changes, and no form of a request or an answer.
- **The switch `work_vm_anywhere`** (`agent_hub.features.WORK_VM_ANYWHERE`) is not changed here; its environments are in `src/agent_hub/features.json`.
  The acceptance run on `dev` with three devices is the condition for switching it on.
  In `dev` the switch goes on first, as the means of that run, by the owner's order of 2026-12-26; `stg` and `prd` need the passed run.
  Later decision, 2026-12-29: by the owner's decision the switch went on in `stg` and `prd` with #4319, without that run as a condition; the run is not evidenced and stays left (package ML-18 of docs/platform/runner-host-inventory.md).
  Off, the hub places no work VM, answers every work start as before and keeps the stream of calls closed.
- **What an updated runner does differently while the switch is off:**
  - the device state lists `work_placements` to it, always empty;
  - it sends `{held: []}` to `POST /v1/device/work-placements/cancel` once a minute, one call per device, and gets `{ended: []}`;
  - a device without a work image, without the volume of its slot homes or without its boundary asks the hub before it refuses a work VM: its poll names the reason as `unready` and is answered like a `close`, so the refusal is the one of today.
    A hub that does not answer holds that refusal back for at most 4 s, also one that takes the request and stays silent.
    The refusal does not wait for the close of the ticket then: it is sent in the background, and one that never arrives leaves a ticket whose lease lapses by itself.
- **What the switch changes once it is on:** the hub places a work start of a device that announced `work.placed` on any eligible device that announced it as well, the caller's own device by the same path.
  A device whose runner does not announce it neither gets nor hands over a work VM and works as before.
- **Deploy order: the hub first, then the runners.**
  The hub of this release knows the two raise files `runner_raises/PR-3488.json`, the state `stopped` of a placement ([ML-18-STOPPED-PLACEMENTS.md](ML-18-STOPPED-PLACEMENTS.md)) and the token.
  The switch waits for no runner: the hub also keeps out every device whose runner is below version 141 or unknown ([ML-18-END-DECIDED-AT-HUB.md](ML-18-END-DECIDED-AT-HUB.md)).
- **The runner version rises by one, `MINIMUM` does not** (`runner_raises/PR-3488.json`, kind `rule`, as for `run.placed` in [ADR-1776.md](ADR-1776.md)).
  A raise of the kind `vm` is for an order about a VM an older runner would carry out wrongly (ADR-1932).
  Here there is none: the hub gives a placement only to a device that announced the token, and takes a start for placing only from such a device.
  This holds for the raise of the stop that keeps the disk as well (`runner_raises/PR-3469.json`, kind `vm`): only a device that announced the token gets such an order.
  A raised minimum would instead take all work from every older device, which today's path serves correctly.
- A target whose runner ends after it started a kept disk again and before the hub answered its `started` keeps that disk: the new runner stops the VM, and the placement starts it again.
  Until now the new runner deleted it as a VM that had served, while the hub still counted the disk as kept.
- A resume that fails on the target leaves the time of the stop there as it was, as the hub does with `kept_until`.
  Until now the target counted its keep time anew, so one that could not reach the hub kept the disk for longer.
- `POST /v1/device/work-placements/cancel` with `stop` for a placement that is stopped already answers a new `resumed_at`, one millisecond on, and changes nothing else.
  A resume sent before that stop and delivered after it names an older attempt then and starts nothing, also when the target was offline in between.
  A runner of before takes the new value from the answer like every other one, and a runner of this release works with a hub of before as until now.
- A target whose end of the stream the hub refuses `busy` opens it again every 2 s for as long as the source's end waits for it (60 s), where the source heard `unpaired` before and began a new stream.
