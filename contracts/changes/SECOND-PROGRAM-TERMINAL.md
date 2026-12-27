# SECOND-PROGRAM-TERMINAL – every session type runs on both agent programs

Additive contract change (ADR-544 "Both agent programs", ADR-1027 section 13, ADR-1012 section 1, ADR-320 section 1).

## Added

- Contract: `api/device-state.response.json` (`sessions[]`)
  - Added: the optional `guest_change`, the name of a guest contract change.
    The hub names `SECOND-PROGRAM-TERMINAL` for a window of the second agent program: a main session of a task without any prompt, which waits in its terminal for the person (`agent_hub.agents.session_decisions`).
    The runner starts the session only in a VM whose guest holds that change, and the start fails `combination_unavailable` when a VM made for it lacks it (`agent_runner.sessions.start`).

## Changed

- `POST /v1/tasks`: a window (`start`), a task handled by an orchestrator session (`handling: orchestrator`) and the hosted orchestrator (`orchestrator`) take the second agent program as well.
  The reason `terminal_window` of `combination_unavailable` names only the third program, which has no terminal.
  The hosted orchestrator takes only the access kind `subscription` (`400 request_invalid` at `/access_kind`).
- `PUT /v1/tasks/{task}/handling`: a task pinned to the second agent program becomes `orchestrator` as one on the first does.

- `api/me-devices.response.json`: `devices[].features` takes up to 64 tokens (`maxItems`, before 60).
  The hub keeps as many of an announcement (`agent_hub.device.features.MAX_FEATURES`), because `program.sessions` is the 61st token of a fully configured central executor.
  A hub still on 60 cuts only `wait.self_pull` of such a device and sends it every hint, as to an older runner.

## Older devices

A runner without the feature `program.sessions` reads past `guest_change`, so the hub places such a window, and a hosted orchestrator on the second program, only on a device that announced it (`agent_hub.scheduler.load.with_type`).
Without such a device the session waits with `combination_unavailable` (`device_runtime`), as for a missing runtime of the program.
