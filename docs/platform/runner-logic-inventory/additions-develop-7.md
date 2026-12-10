# Runner logic inventory: additions for device code develop changed up to e5d951d

The guard of ADR-820 (`tests/platform/test_runner_decisions.py`) came to `develop` with #820 while four pull requests
that change device code were merged around it without its run: #883 (encrypted guest session folders, the sealed guest
journal and the encrypted work VM volume under the task key, ADR-776 section 4), #886 (the wake of a main session that
waits for a subagent's turn or an operation), #384 (CPU health inside every VM and the memory timeline of every job) and
#819 (the load measurement of the device, rule [E-71](../KONZEPT.md#e-71)). Their new modules and the names the guard
flags were read; one decision no item covered is ED-01, the rest decides nothing. #636 (a session's agent acts as the agent
of its task, rule [E-72](../KONZEPT.md#e-72)), merged next, added a grace time to the writer of a typed turn: ED-02.
Line numbers refer to e5d951d.

## Modules

`src/agent_guest/fscrypt.py` | none - sets the fscrypt policies and keys of the session folders (crypto)
`src/agent_guest/journalseal.py` | none - seals the guest journal under the task's key (crypto)
`src/agent_runner/metrics/cpu.py` | none - measures the CPU inside own VMs and reports it
`src/agent_runner/pings/note.py` | ED-01
`src/agent_runner/pings/wake.py` | ED-01
`src/agent_runner/prompts/wake.py` | ED-01
`src/agent_runner/sessions/sealed.py` | none - opens sealed guest journal records (crypto)
`src/agent_runner/taskwipe/folders.py` | none - derives the folder and volume keys from the task key (crypto)
`src/agent_runner/taskwipe/session_request.py` | none - carries the folder key with every start and resume
`src/agent_runner/terminal/attached.py` | ED-02 (added to SE-27, SE-33)
`src/agent_runner/vm/hostload.py` | none - measures own host and reports it; the hub scores (E-71)
`src/agent_runner/workvm/jobmemory.py` | none - reads and checks the memory timeline of an ended job (format, transport)

## Items

### ED-01  The device decides which finished ping wakes a waiting main session, and for how long it tries
- where: `src/agent_runner/pings/wake.py` `WINDOW_S` (59), `_CANDIDATES` (84), `hand_over` (156), `run_once` (187);
  `src/agent_runner/pings/note.py` `ASK` (37), `noted` (41); `src/agent_runner/prompts/wake.py` `instruction_waits`
  (23), `wake_vm` (36)
- names: `agent_runner.pings.wake:WINDOW_S`
- kind: schedule, threshold, policy-check
- decides: that a stored `subagent.finished` or `operation.finished` ping that was not delivered wakes its idle or
  suspended main session with a prompt of the platform, never a subagent and never for an operation of the class `ask`
  or one a working mode's driver wakes for itself; that the wake gives way to an instruction of a person that waits for
  the session and to a credit or model pause; that each reconcile run tries it again only while the ping is younger than
  3600 s, after which the ping stays the fallback; and that the waiting answers of `get_operation` and
  `get_subagent_result` carry the wake note only where a wake follows.
- inputs: the `runner.ping` rows and their `wake` flag, the session's state and depth, the operation's type, the
  deliveries of the session, the billing pause, the device's clock.
- hub knows today: the pings it relays and the prompt of the platform once the device stored it; not the wakes the
  device skipped, deferred or gave up.
- two devices differ: the window counts on the clock of the device that holds the ping, so after a move or with clock
  skew the same ping wakes on one device and is left to the fallback on another; a release with another window or
  another class `ask` wakes differently.
- verdict: moves
- why: WP-12 already moves the pings and the wakes of the working-mode drivers to the hub, which sends a wake as a
  prompt of the platform in the one `prompt_queue` (WP-07); the wake of a waiting main session is the same kind of
  order, and the device delivers what the hub queues.
- adr538: none
- risk: low

### ED-02  The device names the person who typed a turn by its own attach counts and grace time
- where: `src/agent_runner/terminal/attached.py` `GRACE_SECONDS` (50), `LEFT` (48), `writing` (73), `writer` (88); the
  caller `src/agent_runner/credentials/acting.py` (#636)
- names: `agent_runner.terminal.attached:GRACE_SECONDS`
- kind: threshold, local-state
- decides: that a turn of typed text is attributed to the one person attached to write into the session's pane now or
  within the last 120 s, and to nobody when no one or more than one person is or was attached; the counts and the times
  a writer left live in the daemon's memory.
- inputs: the terminal connections of `terminal.connect` on this device, the daemon's monotonic clock.
- hub knows today: the terminal connections it granted and the turn's audit; not the attach counts nor the grace the
  device applied.
- two devices differ: after a restart or a move of the session the counts are gone, so the same typed turn is
  attributed to a person on one device and to nobody on another; a release with another grace names another person.
- verdict: moves
- why: who acts in a turn is CR-01's question, stamped centrally by WP-15; the terminal connections are granted by the
  hub, which can name the writer of a typed turn the same way for every device. The item is in WP-07, which owns
  `terminal/attached.py` (SE-27), so no second package edits that file.
- adr538: none
- risk: low

## Names the guard flags that decide nothing

- `agent_guest.fscrypt` `policy_identifier`, `set_policy`: the fscrypt v2 policy of a directory and its key identifier,
  a step of the encryption (`crypto`).
- `agent_runner.metrics.cpu` `PERCENT_DECIMALS`: the rounding of a reported share (`format`).
- `agent_runner.workvm.jobmemory` `FETCH_TIMEOUT`: how long the runner waits for the timeline of an ended job from its
  VM (`transport`); `MAX_INTERVAL_MS`, `MAX_STEP_MS`, `MAX_TIME_MS`: the bounds of a valid timeline from an untrusted
  VM and of what the hub stores (`format`); `CLOCK_SLACK`: how far a work VM's clock may lie from its host's for the
  VM's own times to be read, a property of the host and its VM (`physics`).
- `agent_runner.workvm.manager` `CRYPT_TIMEOUT`: how long the first opening of the encrypted volume of a work VM may
  take (`transport`).
