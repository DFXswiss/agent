# Restarting the guest services of a session VM without ending sessions (HOT-55)

The two guest services of a session VM - `agent-guest-control` (root: sockets, journal, sessions, text capture) and
`agent-guest-api` (port 7700: hooks, MCP, model gateway) - can be restarted one at a time while the VM's sessions keep
running.
Both restarts are designed for and tested:

- `agent-guest-control`: the session units and their tmux server live in units and scopes of their own, so they keep
  running for the first agent program; the restarted process attaches its transcript and workspace capture again
  (KOR-02, AUD-02 NB-14,
  `tests/platform/guest_linux/test_units_linux.py::test_a_real_restart_of_the_control_unit_keeps_the_running_session`).
  The second agent program reads its turns from pipes of the control process and ends with it.
  The restarted process starts it again by itself on the same conversation: the session keeps its state, is not reported failed and gets a new terminal pane, to which an attached window connects again by itself.
  Its runtime limit goes on from the first start.
  A turn that ran is continued in that conversation, and its prompt runs again only when the conversation does not hold it yet (`tests/platform/guest/sessions/test_codex_session_kinds.py`).
  A session of the second program that was started by a guest without this rule, and every running session of the third program, still ends `failed` with `agent_exited`.
  A guest with a boot key ([ADR-538](../adr/538-a-runner-is-only-hardware.md) §3, guest change
  `ADR-538-P3-boot-key`) draws a **new boot key** with this restart: the key lives in the memory of the control
  process only (`05-runner.md` §5.1).
  The public key the runner keeps for the VM's running sessions
  (`runner.session.boot_key`) is the former one until each session's next start or resume names the new key, and an
  item sealed to the former key cannot be opened any more.
  Nothing is sealed to the boot key yet, so today this
  changes nothing for a session; from the central model relay on (the next part of P3) a restart of the control
  process is followed by a new grant for each session of the VM, and this runbook is updated with that part.
- `agent-guest-api`: it loses the sessions' model credentials, which live only in its memory; the next model request
  of a session reports `guest.error credential_missing`, waits up to 22 s and the runner provisions the credential
  again (KOR-09, golden scenario `kor-09-api-restart`).
  That the runner provisions a credential is the legacy path of
  rule [E-62](../KONZEPT.md#e-62) until [ADR-538](../adr/538-a-runner-is-only-hardware.md) P3: from then, for sessions on platform
  devices whose guest has a boot key, no provider credential reaches the VM, and the runner provisions a relay grant
  of the central executor instead, which it carries sealed and cannot open; devices of an organization (D-538-1), VMs
  of an older golden and running sessions until their next renewal keep the path described here.
  How the restarted service gets a grant it can open is part of P3 (a grant is sealed
  to the gateway's key of the current boot, ADR-538 §3); this runbook is updated with that package.

When to use it: a VM whose services have grown (alert `agent-runner-guest-memory-high` or
`agent-runner-guest-memory-growing`, metric `agent_runner_vm_guest_service_memory_bytes`).
From guest 0.26.0
on, the services stay bounded by themselves (HOT-55); the restart is for VMs that still run an older guest until the
runner replaces them with the new golden image.

## The one rule: never during a running turn

A hook that fails or answers within one second of Claude Code's 15 s hook timeout ends its session `failed` with
`hook_unavailable` (ADR-064 section 2, `agent_guest/hooks.py:_hook_failed`).
During a restart:

- `agent-guest-control` is unreachable for a few seconds (stop with its capture threads, `RestartSec=1s`, start-up
  hooks).
  A call over `api.sock` that comes in that gap waits for the restarted process (at most 10 s and never
  longer than its own limit, `apisock.RECONNECT_SECONDS`), so a short gap fails no hook and no MCP call; a gap longer
  than a decision hook's 8 s still denies the `PreToolUse` and blocks the `UserPromptSubmit`, and a hook that waited
  on the stopping process can be answered late, and the restarted process then ends the session.
- `agent-guest-api` is unreachable for a second or two; a hook in flight gets no answer at all.

Sessions in the state `working` (a turn runs) make hook calls every few seconds.
A running turn of the second program is continued after the restart, but the step it was at is lost.
Restart only while **no session of
the VM is `working`** (`idle`, `suspended` and ended sessions make no hook calls).
The same rule ends sessions of a VM
that answers hooks late for lack of memory: failed hook calls, then `hook_unavailable` (as on 2026-12-01, 20:53 UTC,
when six sessions of one VM were stopped after failed hook calls).

## Procedure (per VM, one service at a time)

1. Read the sessions of the VM and their states from the guest (the runner device, the VM's Lima name `<vm>`):

   ```sh
   limactl shell <vm> sudo sh -c 'curl -s --unix-socket /run/agent-guest/control.sock \
     -H "Authorization: Bearer $(cat /etc/agent-guest/control-token)" http://guest/v1/metrics' \
     | python3 -c 'import json,sys; d=json.load(sys.stdin); print([s["state"] for s in d["sessions"]], d.get("services"))'
   ```

   Continue only when no state is `working`.
   Prefer a quiet moment: a prompt can start a turn at any time.
2. Restart the control process and wait until it answers again:

   ```sh
   limactl shell <vm> sudo systemctl restart agent-guest-control
   limactl shell <vm> sudo sh -c 'curl -s -o /dev/null -w "%{http_code}\n" --unix-socket /run/agent-guest/control.sock \
     -H "Authorization: Bearer $(cat /etc/agent-guest/control-token)" http://guest/v1/health'   # 200
   ```

3. Check step 1 again (still no `working` session), then restart the API process:

   ```sh
   limactl shell <vm> sudo systemctl restart agent-guest-api
   ```

4. Check step 1 once more: the sessions are listed with their states as before and `services` shows both processes at
   their start size (about 25 MB each).

If a session turns `working` between the steps, wait until its turn ended.
Do not restart both services in one
command and do not restart a VM that is short of memory right now (PSI, OOM kills): give it room first (stop idle
sessions or let the runner move them), because a slow guest answers hooks late even without a restart.
