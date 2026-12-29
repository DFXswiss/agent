# ML-18, second part – a work VM starts on any eligible device with room

Spec: `docs/platform/runner-host-inventory.md` (ML-18, "Brief of ML-18"), `docs/platform/adr/2020-a-runner-device-runs-only-a-minimal-vm-launcher-on-macos.md` (D-2020-13, D-2020-14), `docs/platform/spec/03-api.md` section 6.1.

- Behind the switch `work_vm_anywhere` (`GET /v1/config` `features`, its environments in `src/agent_hub/features.json`) `POST /v1/device/work-start` places a start of the kind `work` of a caller that announced `work.placed` on the first eligible device with room, the caller's own device one candidate among the others.
  It answers `placed` (`placement_id`, `device_id`, `placement_state`, `reason`) or `waiting`; a caller without `work.placed`, and every caller while the switch is off, keeps today's answers.
- The switch gates only new placements: a ticket placed while it was on and polled after it went off is judged anew in the caller's class, never answered as the caller's own grant, and its unstarted placement ends `cancelled` with the reason `withdrawn`; a closed ticket whose VM started on a placement answers that placement.
  While the switch is off the job `workplace.switched_off` ends every running or stopped placement, and an unstarted one whose source fell silent, `cancelled` with the reason `switched_off`.
- New device routes, served whether the switch is on or off (a placement made while it was on is settled after it went off).
  `POST /v1/device/work-placements/report` (the target: `accepted`, `refused` with a reason, `alive`, `started`, `ended`; the answer `{state}`).
  `POST /v1/device/work-placements/cancel` (the source: `released`, `stopped`, `session_ended`, `task_closed`, `restart`; the answer `{state}`).
  An unknown placement is `404 not_found`.
- `GET /v1/device/state` lists `work_placements` to every device whose runner announced `work.placed`, also empty, whether the switch is on or off.
- The placements are kept in the new table `hub.work_placement`, and a grant of `hub.work_start` may name another device than its caller for every kind but `ci` (migration `20261222222426_work_placement`).
  A waiting work start may name the reason `ineligible`, which migration `20261219103000_run_placement` admitted for the placed runs.
- `GET /v1/platform/fleet` may count waiting work starts with the reason `ineligible`.
- This change alters no runner: the calls of a placed VM need a stream between the devices, which follows with the runner's wiring after #1776.
  Every runner announces `work.placed` since [ML-18-ANNOUNCED.md](ML-18-ANNOUNCED.md); the acceptance run on `dev` with three devices is the condition for switching it on.
  In `dev` the switch goes on first, as the means of that run, by the owner's order of 2026-12-26; `stg` and `prd` need the passed run.
  Later decision, 2026-12-29: by the owner's decision the switch went on in `stg` and `prd` with #4319, without that run as a condition; the run is not evidenced and stays left (package ML-18 of docs/platform/runner-host-inventory.md).
