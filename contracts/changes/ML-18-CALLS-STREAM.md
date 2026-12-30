# ML-18, third part – the calls of a placed work VM travel over the device sockets

Spec: `docs/platform/runner-host-inventory.md` (ML-18, "Brief of ML-18", section "Stream"), `docs/platform/adr/2020-a-runner-device-runs-only-a-minimal-vm-launcher-on-macos.md` (D-2020-13, D-2020-14), `docs/platform/spec/03-api.md` section 6.2.

All changes are additive.

- The frames `run.open`, `run.data`, `run.credit`, `run.close`, `run.paired` and `run.closed` of `GET /v1/device/ws` take the phase `calls` beside `workspace` and `result`.
  Its `placement` is a row of `hub.work_placement` (contracts/changes/ML-18-WORK-PLACED.md), not a run's attempt.
  An end is admitted once, when it opens, for the placement's recorded source (role `source`) or target (role `target`) while the placement is `running` and its lease lives; every other end gets `run.closed {reason: not_found}`.
  Fragments of at most 40 KiB, the credit window of 16, `PAIR_SECONDS` and `STREAM_SECONDS` are those of the other phases; the hub hands the fragments on in memory and keeps none.
  Since #3341 the phase has places of its own (`CALL_ENDS_PER_SOCKET`, `CALL_ENDS_OF_ROLE`, `CALLS_PER_HUB`) beside `ENDS_PER_SOCKET` of the runs; no frame changes.
  Since #4569 these are 64 per socket and 48 per role (16 and 12 before), with the same 128 streams per hub; no frame changes, and a runner of any version uses them as they are.
- New device hint `work.call {placement_id}`: sent to the placement's target when its source's end of the phase `calls` was admitted, so the target's runner joins its end within the pairing time.
  A runner that does not know the hint logs it as unknown (`hint_unknown`) and changes nothing.
- The audit actions `run_stream.connect` and `run_stream.close` take the phase `calls`; their target kind is then `work_placement`.
- The whole phase is behind the switch `work_vm_anywhere`: while it is off, a frame naming the phase `calls` breaks the form exactly as before this change (the socket closes with 1008), no statement runs and no hint is sent.
  Switching the switch off therefore ends the calls of every running placed VM at their next frame.
  The job `workplace.switched_off` (ML-18-WORK-PLACED.md) then ends its placement (`cancelled`, reason `switched_off`), unless the source's cancel, `source_gone` or the lease ended it before; the routes of the placement keep serving it.
  The job runs every 60 s; it leaves a placement whose ticket another transaction holds, and those beyond 2,000 in one pass, to its next pass.
- No route, table, migration or column changes, and no runner behaviour changes: the runner's stream end of the phase `calls` (`agent_runner.workvm.calls`) is not wired into the daemon yet, no runner announces `work.placed`, and the runner version does not rise.
