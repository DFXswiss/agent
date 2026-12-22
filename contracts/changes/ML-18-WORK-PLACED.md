# ML-18, second part – a work VM starts on any eligible device with room

Spec: `docs/platform/runner-host-inventory.md` (ML-18, "Brief of ML-18"), `docs/platform/adr/2020-a-runner-device-runs-only-a-minimal-vm-launcher-on-macos.md` (D-2020-13, D-2020-14), `docs/platform/spec/03-api.md` section 6.1.

- Behind the switch `work_vm_anywhere` (`GET /v1/config` `features`, off in staging and production) `POST /v1/device/work-start` places a start of the kind `work` of a caller that announced `work.placed` on the first eligible device with room, the caller's own device one candidate among the others.
  It answers `placed` in the form of #1776 (`placement_id`, `device_id`, `placement_state`, `duplicate` false, `reason`, `outcome` null) or `waiting`; a caller without `work.placed`, and every caller while the switch is off, keeps today's answers.
- New device routes `POST /v1/device/work-placements/report` (the target: `accepted`, `refused` with a reason, `alive`, `started`, `ended`; the answer `{state}`) and `POST /v1/device/work-placements/cancel` (the source: `released`, `stopped`, `session_ended`, `task_closed`, `restart`; the answer `{state}`).
- `GET /v1/device/state` lists `work_placements` to every device whose runner announced `work.placed`, also empty.
- `hub.run_placement` takes the kind `work` without an operation, and a grant of `hub.work_start` may name another device than its caller for the kind `work` (migration `20261222222426_work_placement`, after `20261219103000_run_placement` of #1776).
- **Deploy order: #1776, then this change; the hub first, then the runners.**
  The raise of the runner version is `runner_raises/PR-2142.json` of kind `vm`; the hub places a start only between devices that announced `work.placed`, so the hub's `MINIMUM` need not follow.
