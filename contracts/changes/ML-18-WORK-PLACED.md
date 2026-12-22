# ML-18, second part – a work VM starts on any eligible device with room

Spec: `docs/platform/runner-host-inventory.md` (ML-18, "Brief of ML-18"), `docs/platform/adr/2020-a-runner-device-runs-only-a-minimal-vm-launcher-on-macos.md` (D-2020-13, D-2020-14), `docs/platform/spec/03-api.md` section 6.1.

- Behind the switch `work_vm_anywhere` (`GET /v1/config` `features`, off in every environment) `POST /v1/device/work-start` places a start of the kind `work` of a caller that announced `work.placed` on the first eligible device with room, the caller's own device one candidate among the others.
  It answers `placed` (`placement_id`, `device_id`, `placement_state`, `reason`) or `waiting`; a caller without `work.placed`, and every caller while the switch is off, keeps today's answers.
- New device routes, only while the switch is on: `POST /v1/device/work-placements/report` (the target: `accepted`, `refused` with a reason, `alive`, `started`, `ended`; the answer `{state}`) and `POST /v1/device/work-placements/cancel` (the source: `released`, `stopped`, `session_ended`, `task_closed`, `restart`; the answer `{state}`).
- `GET /v1/device/state` lists `work_placements`, while the switch is on, to every device whose runner announced `work.placed`, also empty.
- The placements are kept in the new table `hub.work_placement`; a grant of `hub.work_start` may name another device than its caller for every kind but `ci`, and its reason may be `ineligible` (migration `20261222222426_work_placement`).
- `GET /v1/platform/fleet` may count waiting work starts with the reason `ineligible`.
- No runner announces `work.placed` yet and no runner behaviour changes: the calls of a placed VM need a stream between the devices, which follows with the runner's wiring after #1776.
  The switch stays off until then.
