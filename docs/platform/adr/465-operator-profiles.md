# ADR-465: Operator profiles – a platform operator takes a py-spy profile of a guest's or the runner's process through a device request

Status: Accepted (2026-12-02) · Decision of the client · Specification: `docs/platform/spec/05-runner.md` §5.6 ·
Decision 6 amended by the addendum of 2026-12-02 (the operator's root only on platform devices)
Superseded in part by [ADR-538](538-a-runner-is-only-hardware.md) (2026-12-03, rule E-62): the platform profile no longer installs the `login` extra and Chromium.
Amended by [ADR-820](820-a-device-decides-nothing.md) (2026-12-21, rule E-76, work package WP-00): decision 6 and its addendum: whether the runner account gets root in the guest VMs is the hub's `guest_operator_root` per device (on for platform devices, off for an organisation's), no setting and no install profile - the device state's `decisions`, which the hub stores per device;
the device holds no default of its own.
Amended on 2026-12-31 by [ADR-4749](4749-a-full-access-agent-is-never-restricted-compared-with-its-person.md): decision 2 is superseded where it refuses a profile to the operator's own agent with full access; a session without full access still takes none.
Opened by [ADR-5431](5431-a-device-serves-the-consents-and-the-process-profile-of-an-agent-with-full-access.md): the device serves the operator's agent that its own verified log proves to have full access, and refuses every other agent as before.

- [KONZEPT](../KONZEPT.md): [E-50](../KONZEPT.md#e-50)
- Deviates from DESIGN.md: no

## Context
On a platform device the guest control process of each runner VM used 1.5-2 cores while its sessions were idle, with
thousands of context switches per second per thread.
It could not be profiled: the operator's shell in a VM has no
root, no sudo and no profiler, and `/proc` of root processes is unreadable.
The task asks for a profile at any time,
without a root shell and without weakening the session sandbox.
The platform owner then decided that the operator
has root in every guest VM anyway (decision 6); the profile command stays the journaled, bounded path that needs
no shell on the device.

## Decision
1. **Path.**
   A new device request kind `process.profile` (`agent-platform device profile`), served by the runner
   (`agent_runner/profiling/requests.py`).
   Reused: the device request channel (HPKE sealed, signed, hub relay and
   audit, ADR-078), the guest control socket with its token (`POST /v1/profile`, a control route like
   `/v1/metrics`), the platform role `operator` of the verified platform log (as the operator's subscriptions use
   it), and the root wrapper plus sudoers pattern of the work VMs and the DFU restore (ADR-059, ADR-325).
2. **Who.**
   Only a request the user signed itself, of a user with the role `operator`; a request of an agent is
   refused, so no session and no hosted orchestrator can start a capture.
   No MCP tool, no API port route, no
   `api.sock` op; nftables and peer checks are unchanged.
3. **Never local variables.**
   One module (`agent_guest/profiler.py`) builds every py-spy command line and refuses one
   with `--locals`; the runner's wrapper takes only a closed list of flags.
4. **No effect beyond sampling.**
   `--nonblocking` - except for `native`, which py-spy can only sample by pausing each
   sampled thread for that moment (it refuses the pair) -, one capture per process (the request's slot is its `vm`
   and `target`), bounded duration (300 s), rate (1000/s) and output (64 MiB; at most 3.75 MiB of gzip, 24 chunks of
   160 KiB, in the answer, so that every response of the request together stays below the 8 MiB one hub answer may
   have for the command line; a larger profile is `too_large` before it is sent); the runner checks and compresses
   in a worker thread, never on its event loop.
5. **Pinned.** py-spy 0.4.4 by wheel URL and sha256: in the golden (`images/versions.json`) and on the platform
   device's install path (`agent-runner service install --profile platform`); nothing is fetched at capture time.

6. **The operator's root in every guest VM** (scope extension, decided by the platform owner on 2026-12-02).
   The
   Lima default user - the runner account on the host, reached with `limactl shell`, the only member of
   `agent-ctl` - has `ALL=(root) NOPASSWD: ALL` in every golden, production included (`sudoers.in`, written by
   `harden.sh` at every boot in place of cloud-init's grant).
   Work VMs already give their operator root.
   Unchanged:
   session users have no sudo rule and are in no group the rule names; nftables, the peer/UID checks, the turn check,
   Landlock and the units' sandbox; TEST_MODE keeps its own grant (ADR-036) and is not used for this.

   *What the runner account could do before:* it owns the Lima instance directory - it can stop, start and delete
   the VM, read and write its disk image while the VM is stopped (and so change the guest code or read every
   workspace and transcript), and it holds the control token, so through the control socket it can start sessions,
   import and export files and read the journal.
   The VM never protected its contents against this account; the
   hardening only kept it from acting inside a *running* guest beyond restarting the guest services.

   *What the grant adds:* live root inside running guests, without stopping them and without the sessions noticing:
   reading the memory and `/proc` of every process, the credentials of running sessions while they are in use (model
   gateway tokens, connected-account tokens, the transient unit files in `/run/systemd/transient`), tracing a Claude
   process, and changing nftables, the sandbox or the guest's code at run time.
   A compromise of the runner account on
   the host is therefore at once a silent, live compromise of every running session's secrets; before, it needed a
   visible stop of the VM or went through the journaled control API, which hands out no credentials.
   The protection
   now rests on the runner account on the host and on who controls it.
   That account has no general root there: its
   only sudo rules are the work VM wrapper as the slot accounts, the read-only `pfctl` commands (ADR-059), on a
   controller of dedicated Macs `macvdmtool dfu` (ADR-325) and the profile wrapper of decision 2; its `limactl shell` key stays in its private home.
   Sessions themselves gain nothing.

   *Who gets it:* the rule is in the golden, so it gives root to the runner account of **every** device that runs
   these goldens - also an organisation's own device (ADR-074).
   There, whoever controls that device's runner
   account (normally its owner) gets live root in every session VM of that device, including the sessions of other
   members of the organisations the device serves and their credentials while in use.
   The decision names "the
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
Decision 6 was asked for the platform operator on the operator's own platform devices.
As merged it also gave the
runner account of every organisation device root in every guest VM: more than was asked and more than least
privilege.
The grant is now a property of the device's install profile, not of the golden:

1. **The switch.**
   The runner setting `GUEST_OPERATOR_ROOT` (`on`/`off`, with the other settings of
   `05-runner.md` §1.3): `on` by default on platform devices (`service install --profile platform`, or a device
   enrolled as a platform device), `off` on organisation devices and before enrollment; `--profile platform|org`
   writes it into the LaunchDaemon environment like `LOGIN_AUTOMATION`, and an explicit value wins - the documented
   way an organisation's device admin switches it on (`runbooks/runner-installation.md` §3a).
   Any other value is
   `config_invalid`.
   `TEST_MODE` is not used for it and is unchanged (ADR-036).
2. **Handed to the guest like the control token.**
   The runner sets the Lima parameter `AGENT_GUEST_OPERATOR_ROOT`
   at every start of a guest VM - the first start of a clone and every restart (`vm/pool.py`
   `VmEnv.guest_params`, `vm/lifecycle.py`) - but only when the instance's `lima.yaml` declares it: Lima 2.x refuses
   to start an instance with a parameter no provisioning script uses, so a VM of an older golden starts as before.
   The value is no secret and stays in `lima.yaml`; a change applies to every VM at its next boot, and the warm pool
   VM of the other value is never handed out (`Pool.take` skips and deletes it) and is replaced at the next refill
   (`Pool.purge`, like a VM of another size), so a device switched off never hands out a VM that still gives the
   runner account root.
   A `lima.yaml` or a declared value that cannot be read, or a failed instance lookup, counts as
   the other value, and a start whose `lima.yaml` cannot be read or whose lookup fails does not go ahead without the
   parameter (fail closed); an instance that no longer exists is still reported by the start itself (HOT-38).
3. **Applied at every boot, fail closed.**
   The golden's provisioning step stages the parameter on the root-only
   tmpfs, `agent-guest-harden.service` reads it at every boot: exactly `on` writes `sudoers-operator-root.in`
   (`ALL`), anything else - `off`, an unknown value, no parameter at all - writes `sudoers.in`, the rule of
   `05-runner.md` §3.1 as it was before decision 6 (the two service restarts and Lima's two reads, HOT-34).
   On a
   boot that is not `on`, a full grant of an earlier boot is removed before anything can fail, so a failed boot
   never keeps it.
   Session users get no sudo rule in either case.
   The real script is tested as root for every case
   (`tests/platform/guest_linux/test_harden_linux.py`), and the attack suite's extended OS probe checks it on a real
   guest: its clones start like an organisation device's, so `lima_sudo_rule` must be the restricted rule and
   `session_sudo` must find no session user with sudo (`agent_doubles/atk/guest_probe.py`).
4. **Profiles on a restricted device.**
   `agent-platform device profile` needs neither the grant nor a narrower sudo
   rule.
   Evidence: the runner serves `process.profile` for a guest target through the control socket with the
   control token (`agent_runner/profiling/requests.py` `guest_profile` -> `GuestClient.profile`, `POST
   /v1/profile`), and the guest's control process runs py-spy itself (`agent_guest/control_routes/profile.py`
   `capture` -> `profiler.capture`, a subprocess of `agent-guest-control.service`, `User=root`); the Lima default
   user's sudo is never used on that path, which is why the capture runs unchanged on a VM booted with `off`
   (`tests/platform/runner/vm/test_operator_root.py`).
   A sudo rule for the pinned py-spy was weighed and refused: a
   sudoers argument pattern (`py-spy dump --pid *`) also matches further arguments such as `--locals`, so the no-locals
   rule of decision 3 could not be enforced without yet another root wrapper, and the rule would let the runner account
   read the stacks of every process of the VM, the sessions' included - more than the restricted rule gives.
   Only
   the manual `limactl shell <vm> sudo py-spy …` of the consequences needs the grant; it stays on platform devices.
5. **Rollout and migration.**
   Platform devices keep root in their guest VMs without a step: their device kind gives
   `on`, a reinstall with `--profile platform` writes it.
   An organisation device that already runs a golden of
   decision 6 keeps that golden's rule in each of its VMs until the VM runs a golden built with this addendum: the
   golden of decision 6 has no parameter and always writes `ALL`, and the runner hands that golden no parameter.
   The
   rule goes when the device builds the new golden and its VMs move to it (`05-runner.md` §3.6; a pool VM or a new
   clone at once, a workgroup VM once its sessions are paused with a checkpoint, or by `POST …/vms/{vm}/switch`).
   Until then the old VMs keep live root for the runner account; a device admin who wants it gone at once retires the
   old golden (`agent-runner image retire`) after the new one is ready.
   The order runner-then-golden is safe: a new
   runner with an old golden passes nothing; a new golden with an old runner gets no parameter and is restricted
   (on a platform device that runner is updated together with the golden).

*What changes for decision 6:* its rule now applies only where `GUEST_OPERATOR_ROOT` is `on`; the analysis of what
the grant adds and who gets it stays true for those devices.
On every other device the runner account's rights in a
running guest are again those before decision 6.

## Addendum (2026-12-07): two sudo rules for the volume of the work VMs
The list of the runner account's only sudo rules in decision 6 ("its only sudo rules are …") is longer since the
HOT-25 addendum of 2026-12-04 (`docs/platform/decisions/HOT-25.md`): on a device with work VM slots the sudoers rule
of `workvm install` (`accounts.sudoers`) also lets the runner account run as root exactly `diskutil unmount <UUID>`
and `diskutil mount -mountPoint /var/agent-workvm <UUID>`, both only for the UUID of the device's own `AgentWorkVM`
volume, so the daemon mounts that volume back when macOS unmounted it.
Neither command reaches into a guest VM; the
analysis of decision 6 is otherwise unchanged.
