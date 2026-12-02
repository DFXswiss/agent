# ADR-465: Operator profiles – a platform operator takes a py-spy profile of a guest's or the runner's process through a device request

Status: Accepted (2026-12-02) · Decision of the client · Specification: `docs/platform/spec/05-runner.md` §5.6

- [KONZEPT](../KONZEPT.md): [E-50](../KONZEPT.md#e-50)
- Deviates from DESIGN.md: no

## Context
On a platform device the guest control process of each runner VM used 1.5-2 cores while its sessions were idle, with
thousands of context switches per second per thread. It could not be profiled: the operator's shell in a VM has no
root, no sudo and no profiler, and `/proc` of root processes is unreadable. The task asks for a profile at any time,
without a root shell and without weakening the session sandbox. The platform owner then decided that the operator
has root in every guest VM anyway (decision 6); the profile command stays the journaled, bounded path that needs
no shell on the device.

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
4. **No effect beyond sampling.** `--nonblocking` - except for `native`, which py-spy can only sample by pausing each
   sampled thread for that moment (it refuses the pair) -, one capture per process (the request's slot is its `vm`
   and `target`), bounded duration (300 s), rate (1000/s) and output (64 MiB; at most 3.75 MiB of gzip, 24 chunks of
   160 KiB, in the answer, so that every response of the request together stays below the 8 MiB one hub answer may
   have for the command line; a larger profile is `too_large` before it is sent); the runner checks and compresses
   in a worker thread, never on its event loop.
5. **Pinned.** py-spy 0.4.4 by wheel URL and sha256: in the golden (`images/versions.json`) and on the platform
   device's install path (`agent-runner service install --profile platform`); nothing is fetched at capture time.

6. **The operator's root in every guest VM** (scope extension, decided by the platform owner on 2026-12-02). The
   Lima default user - the runner account on the host, reached with `limactl shell`, the only member of
   `agent-ctl` - has `ALL=(root) NOPASSWD: ALL` in every golden, production included (`sudoers.in`, written by
   `harden.sh` at every boot in place of cloud-init's grant). Work VMs already give their operator root. Unchanged:
   session users have no sudo rule and are in no group the rule names; nftables, the peer/UID checks, the turn check,
   Landlock and the units' sandbox; TEST_MODE keeps its own grant (ADR-036) and is not used for this.

   *What the runner account could do before:* it owns the Lima instance directory - it can stop, start and delete
   the VM, read and write its disk image while the VM is stopped (and so change the guest code or read every
   workspace and transcript), and it holds the control token, so through the control socket it can start sessions,
   import and export files and read the journal. The VM never protected its contents against this account; the
   hardening only kept it from acting inside a *running* guest beyond restarting the guest services.

   *What the grant adds:* live root inside running guests, without stopping them and without the sessions noticing:
   reading the memory and `/proc` of every process, the credentials of running sessions while they are in use (model
   gateway tokens, connected-account tokens, the transient unit files in `/run/systemd/transient`), tracing a Claude
   process, and changing nftables, the sandbox or the guest's code at run time. A compromise of the runner account on
   the host is therefore at once a silent, live compromise of every running session's secrets; before, it needed a
   visible stop of the VM or went through the journaled control API, which hands out no credentials. The protection
   now rests on the runner account on the host and on who controls it. That account has no general root there: its
   only sudo rules are the work VM wrapper as the slot accounts, the read-only `pfctl` commands (ADR-059), on a
   controller of dedicated Macs `macvdmtool dfu` (ADR-325) and the profile wrapper of decision 2; its `limactl shell` key stays in its private home. Sessions themselves gain nothing.

   *Who gets it:* the rule is in the golden, so it gives root to the runner account of **every** device that runs
   these goldens - also an organisation's own device (ADR-074). There, whoever controls that device's runner
   account (normally its owner) gets live root in every session VM of that device, including the sessions of other
   members of the organisations the device serves and their credentials while in use. The decision names "the
   operator"; on a platform device that is the platform's operator, on an own device it is the device's owner.

## Consequences
- An operator gets speedscope JSON, an SVG flame graph and the hottest frames on their own computer
  (`runbooks/profiling.md`).
- Work VMs run no guest process and have no target; a guest older than 0.29.0 has no route.
- On macOS the runner account gains exactly one root command: the wrapper, which picks the runner's own PID itself.
- With decision 6 an operator can also run py-spy by hand (`limactl shell <vm> sudo /opt/agent-guest/bin/py-spy
  dump --pid …`); `agent-platform device profile` stays the path that is journaled, bounded and free of local
  variables, and the one that works without a shell on the device.

## Addendum (2026-12-02): the operator's root only on platform devices
In progress.
