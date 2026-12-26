# ML-18 – the screencast and the SSH agent relay of a placed work VM

Spec: `docs/platform/runner-host-inventory.md` (ML-18), `docs/platform/adr/2020-a-runner-device-runs-only-a-minimal-vm-launcher-on-macos.md` (D-2020-13), `docs/platform/adr/904-hosted-session-with-the-owners-full-capabilities.md` (decision 9), `docs/platform/spec/03-api.md` section 6.2.

All changes are additive.

- The sealed records between the two devices (`agent_runner.workvm.remote`) carry two long-lived processes beside the calls: the kinds `browser.stream` (the browser's screencast) and `agent` (the relay of a job's SSH agent).
  Their `call.open` is `{call, kind, argv}`; new are `call.started`, `call.grant {call, n}` and `call.end`, and `call.data` and `call.out` of such a process go both ways while it runs, `more` false being the half close.
  The hub sees none of it: the records are sealed end to end as before.
- Each direction of each process has a window of 128 KiB, granted again as the reader takes it, and at most 16 processes of one placement run at once.
- A stream that breaks ends its processes, and no start and no byte of one is repeated.
- `STREAM_SECONDS` (one hour) no longer bounds the phase `calls` of `GET /v1/device/ws`: a transfer of that phase ends `CALLS_SECONDS` after its pairing (24 hours, `run.closed {reason: expired}`), whatever runs on it.
  The source opens a new stream before a process starts on one older than 16 hours, unless another relay of an SSH agent runs there; a relay that starts beside such an older one ends with that stream.
  This replaces the sentence of [ML-18-CALLS-STREAM.md](ML-18-CALLS-STREAM.md) that names `STREAM_SECONDS` as shared by all phases.
  It is a timer of the hub process: no statement, table, route or column changes.
- No runner uses the records yet: no runner announces `work.placed`, the daemon wires neither end, and the runner version does not rise.
