# ADR-465: Operator profiles – a platform operator takes a py-spy profile of a guest's or the runner's process through a device request

Status: Accepted (2026-12-02) · Decision of the client · Specification: `docs/platform/spec/05-runner.md` §5.6

- [KONZEPT](../KONZEPT.md): [E-50](../KONZEPT.md#e-50)
- Deviates from DESIGN.md: no

## Context
On a platform device the guest control process of each runner VM used 1.5-2 cores while its sessions were idle, with
thousands of context switches per second per thread. It could not be profiled: the operator's shell in a VM has no
root, no sudo and no profiler, and `/proc` of root processes is unreadable. The task asks for a profile at any time,
without a root shell and without weakening the session sandbox.

## Decision
1. **Path.** A new device request kind `process.profile` (`agent-platform device profile`), served by the runner
   (`agent_runner/profiling/requests.py`). Reused: the device request channel (HPKE sealed, signed, hub relay and
   audit, ADR-078), the guest control socket with its token (`POST /v1/profile`, a control route like
   `/v1/metrics`), the platform role `operator` of the verified platform log (as the operator's subscriptions use
   it), and the root wrapper plus sudoers pattern of the work VMs and the DFU restore (ADR-059, ADR-325).
2. **Who.** Only a request the user signed itself, of a user with the role `operator`; a request of an agent is
   refused, so no session and no hosted orchestrator can start a capture. No MCP tool, no API port route, no
   `api.sock` op; nftables and peer checks are unchanged.
3. **Never local variables.** One module (`agent_guest/profiler.py`) builds every py-spy command line and refuses one
   with `--locals`; the runner's wrapper takes only a closed list of flags.
4. **No effect beyond sampling.** `--nonblocking`, one capture per process, bounded duration (300 s), rate (1000/s)
   and output (64 MiB; 98 chunks of 160 KiB gzip in the answer).
5. **Pinned.** py-spy 0.4.4 by wheel URL and sha256: in the golden (`images/versions.json`) and on the platform
   device's install path (`agent-runner service install --profile platform`); nothing is fetched at capture time.

## Consequences
- An operator gets speedscope JSON, an SVG flame graph and the hottest frames on their own computer
  (`runbooks/profiling.md`).
- Work VMs run no guest process and have no target; a guest older than 0.28.0 has no route.
- On macOS the runner account gains exactly one root command: the wrapper, which picks the runner's own PID itself.
