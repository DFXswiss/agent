# Runner logic inventory: additions for the names the guard flags (runner)

## Modules

`src/agent_runner/inbox/pull.py` | AR-01
`src/agent_runner/sync/ws.py` | AR-02
`src/agent_runner/metrics/tasks.py` | AR-03
`src/agent_runner/subagents/store.py` | AR-04
`src/agent_runner/terminal/attached.py` | AR-05

## Items

### AR-01  How often the device pulls its events from the hub
- where: `src/agent_runner/inbox/pull.py` `Inbox.loop` (858), `PERIOD_S` (125), `RETRY_FIRST_S` (126), `Inbox._wait_after` (849), `Inbox._settle` (359)
- names: `agent_runner.inbox.pull:PERIOD_S`, `agent_runner.inbox.pull:RETRY_FIRST_S`
- kind: schedule, retry-policy
- decides: that the inbound events are pulled every 30 s, besides every pull a hint (also `reconcile` after lost hints), a reconnect, a stored key (`keys_stored` -> `Inbox.key_arrived`), a new scope or a pull cut at its round limit asks for, and that a failed pull or one that left a scope blocked by a failing consumer or begin, whoever started it, is tried again after 1 s, doubling up to that period (ADR-1191).
- inputs: the device's clock, the pull trigger of the connection, a key a wraps run stored, the wake of a new scope, the outcome of the last pull of any caller.
- hub knows today: nothing of the period; it answers each `POST /v1/device/pull` and sends hints over the connection (the hub code was not searched for a matching constant).
- two devices differ: a device with another period receives prompts and settings later or earlier when a hint was lost, so the same event takes effect at different times.
- verdict: stays
- why: the device has to ask by itself to learn anything when no hint reaches it, as for the desired state (SE-63); the hub may send the period with the device state, but the poll itself cannot be ordered by a hub the device does not hear.
  Since ADR-1191 the hub hints a runner of `wait.self_pull` only for the kinds a device consumes, so the device also asks by itself after a failure, which no hint ends: soon at first and ever more rarely while it lasts, the loop never more often than once a second (`sync.backoff.Backoff`, the backoff of the connection, without jitter).
- adr538: none
- risk: low

### AR-02  How often the device reports its capacity, sessions and VMs
- where: `src/agent_runner/sync/ws.py` `WsClient._next_beat` (286), `HEARTBEAT_S` (136)
- names: `agent_runner.sync.ws:HEARTBEAT_S`
- kind: schedule
- decides: that the heartbeat frame with the capacity, the sessions and the VMs is sent every 15 s, and earlier only when a VM changed its state.
- inputs: the device's clock, the VM area's request for an early frame.
- hub knows today: the frames as they arrive; its scheduler and its failover jobs work with their own time constants (`src/agent_hub/failover/jobs.py`), and no place was found where it sends the interval to the device.
- two devices differ: a device with a longer interval is placed on older capacity figures and is taken for lost later or earlier than the hub's failover time assumes.
- verdict: moves
- why: the hub sends the heartbeat interval with the answer to the connect or with the device state, next to its own failover time; until the connect answer names it the device sends no heartbeat frame of its own schedule, and a missing interval fails `decision_missing heartbeat_interval`.
- adr538: none
- risk: low

### AR-03  How often the device measures the host, its VMs and its sessions
- where: `src/agent_runner/metrics/tasks.py` `run` (51), `INTERVAL_S` (30)
- names: `agent_runner.metrics.tasks:INTERVAL_S`
- kind: schedule
- decides: that one round of measurements is taken every 15 s, whatever the hub connection does, and with it how many samples reach the outbox and the hub.
- inputs: the device's clock, the duration of the last round.
- hub knows today: the samples (CT-36 holds back and drops them); not the interval, which the code only names as the scrape interval of the monitoring stack.
- two devices differ: series of two devices have different resolutions and different outbox load, and limits read from them (memory light, alarms) react at different speeds.
- verdict: moves
- why: the hub sends the sampling interval with the device state; the device measures with the last value it was given while the hub cannot be reached.
- adr538: none
- risk: low

### AR-04  How long an ended subagent is still watched
- where: `src/agent_runner/subagents/store.py` `children` (24), `RECENT_S` (20); `src/agent_runner/subagents/turns.py` `Turns.ping_earlier` (462); `src/agent_runner/subagents/controller.py` `Subagents._prune` (506)
- names: `agent_runner.subagents.store:RECENT_S`
- kind: threshold, local-state
- decides: that a subagent is watched for 3600 s after it ended (the finished ping, the settling of its final text, the pings of earlier turns) and that after this time the device forgets it and tells the parent nothing more about it.
- inputs: `runner.session.ended_at`, the clocks of the device and of its store, the in-memory notes of the daemon.
- hub knows today: the pings and results that arrive; not the window (the hub code was not searched for a counterpart).
- two devices differ: a ping that was still owed when the daemon was down for more than the window is never sent, so the parent waits for an end the hub already has in its events; a device with another window tells it.
- verdict: moves
- why: the hub has every instruction and every end of a turn in its events and says which ends are still owed to the parent; the device delivers what it is told instead of applying a window of its own.
- adr538: none
- risk: low

### AR-05  How long a person who left a session's pane still counts as its writer
- where: `src/agent_runner/terminal/attached.py` `writer` (88), `GRACE_SECONDS` (50); `src/agent_runner/credentials/session_state.py` `observe` (22)
- names: `agent_runner.terminal.attached:GRACE_SECONDS`
- kind: threshold, local-state
- decides: that the one person attached to write into a session's pane is still named as the writer of a typed turn for 120 s after their last write connection ended, so a turn the guest journals a moment after the keys is attributed to them (KONZEPT E-72, ADR-636 point 5).
- inputs: the write connections to the pane that are open on this device, the device's monotonic clock.
- hub knows today: every write connection it paired with its verified user and when it ended (`terminal.connect`, `terminal.close {reason, seconds, bytes}`); not that a typed turn began and when, which only the device's guest journals, and nothing of the keys (rule E-46).
- two devices differ: a device with another window names the writer of a turn journalled late, or names nobody; the name decides no right, credential or co-author, but it is the `triggered_by` of the turn's operations and the person of its usage and runtime items, so the hub's per-person consumption (`hub.charge_person_daily`) differs.
- verdict: moves
- why: the device reports that a typed turn began and when; the hub names the writer from its own records of the paired write connections and holds the window, as the acting person of every other turn moves to the hub with CR-01 (WP-15).
- adr538: none
- risk: low
