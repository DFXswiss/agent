# ML-18 – the screencast and the SSH agent relay of a placed work VM

Spec: `docs/platform/runner-host-inventory.md` (ML-18), `docs/platform/adr/2020-a-runner-device-runs-only-a-minimal-vm-launcher-on-macos.md` (D-2020-13), `docs/platform/adr/904-hosted-session-with-the-owners-full-capabilities.md` (decision 9), `docs/platform/spec/03-api.md` section 6.2.

All changes are additive, except that one frame no runner waits for is no longer sent (the end that leaves, below).

- The sealed records between the two devices (`agent_runner.workvm.remote`) carry two long-lived processes beside the calls: the kinds `browser.stream` (the browser's screencast) and `agent` (the relay of a job's SSH agent).
  Their `call.open` is `{call, kind, argv}`; new are `call.started`, `call.grant {call, n}` and `call.end`, and `call.data` and `call.out` of such a process go both ways while it runs, `more` false being the half close.
  A `call.end` in place of the rest of a call's input gives that call up: the target drops the partial input, which starts nothing; a call that already runs from an earlier stream runs on.
  The hub sees none of it: the records are sealed end to end as before.
- Each direction of each process has a window of 128 KiB, granted again as the reader takes it, and at most 16 processes of one placement run at once.
- A stream that breaks ends its processes, and no start and no byte of one is repeated.
- `STREAM_SECONDS` (one hour) no longer bounds the phase `calls` of `GET /v1/device/ws`: a transfer of that phase lasts as long as its placement runs.
  Every `STREAM_SECONDS` the hub repeats the check of the target's end and ends the transfer (`run.closed {reason: expired}`) when the placement no longer runs, its lease ran out or `work_vm_anywhere` is off.
  A check that fails ends nothing and is repeated after `CHECK_AGAIN_SECONDS` (60 s).
  This replaces the sentence of [ML-18-CALLS-STREAM.md](ML-18-CALLS-STREAM.md) that names `STREAM_SECONDS` as shared by all phases.
  It is a timer of the hub process with the existing statement over the primary key of `hub.work_placement` once an hour per open stream, none per frame; no table, route or column changes.
- In every phase of `GET /v1/device/ws`, the end that leaves with `run.close` no longer gets a `run.closed` itself; the other end gets it as before.
  An end that opened the same phase again at once took the late frame as its own and broke; no runner version waits for it, because each forgets its end before it sends `run.close`.
- An end of a runner ignores `run.data`, `run.credit` and a `run.closed` of the reasons `source_left`, `target_left`, `flow` and `expired` until its own `run.paired`, and sends neither data nor credit once it left.
  They belong to the transfer the device left before: the hub ends a transfer `flow` before its pairing only for data or credit sent too early, which no end of a runner sends.
  An end that opened the same phase again at once took them as its own and broke, in every phase.
- No runner uses the records yet: no runner announces `work.placed`, the daemon wires neither end, and the runner version does not rise.
