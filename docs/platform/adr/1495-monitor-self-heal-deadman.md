# ADR-1495: A monitor heals itself after a failed session, and its dead-man alert goes straight to Telegram

Status: Proposed (2026-12-17); amends [ADR-940](940-monitor-mode.md) §3 (the placement of a monitor's main session), §7 (the monitor of the monitors and Telegram), §8 (routes) and §9 (records).

- [KONZEPT](../KONZEPT.md): [E-76](../KONZEPT.md#e-76), [E-66](../KONZEPT.md#e-66), [E-62](../KONZEPT.md#e-62), [E-88](../KONZEPT.md#e-88)
- Deviates from DESIGN.md: no
- Summary: The hub places a monitor's main session again after a session that failed, with a backoff and at most three placements per hour, and hands the new session one platform prompt that names the failure and the last successful run.
  When a monitor has had no successful run for its stale time, the hub orders one plain German message to the owner, and the device that serves the owner's Telegram channel sends it as a fixed text to the linked chats - independent of the monitor's session and of the hosted orchestrator's session and model.
  One more message tells when the restart failed for good, one when the monitor runs again; nothing repeats while the state is unchanged.
  `POST /v1/me/telegram/test` sends a test message through the same path.

(Numbered after its pull request, `adr/README.md`.)

## Context

- Monitor task #1635 (interval 300 s) on 2026-12-17: its main session stalled twice (a suspended session starts `resuming`, never finishes, and the hub fails it `stalled` after 20 minutes).
  The placement of ADR-940 §3 then placed one new session with the reason `monitor`; when that one failed too, its rule "a session this placement started that `failed` is not placed again" forbade any further placement.
  The monitor ran no check for six hours, until a person wrote to the task.
- The hub marked the monitor `stale` (audit `monitor.state` at 01:30 and 10:43 UTC) and ordered `hub.monitor_notice` rows, but those are listed only while the owner's hosted orchestrator's newest main session is live.
  It was not, and nothing restarts it: the last delivered notice was of 2026-12-16 12:50 UTC, and the owner heard nothing on Telegram.
- Even when delivered, that path needs a model turn of the orchestrator that writes a text the Telegram mirror then sends: the alarm depends on the very kind of session whose failure it is to report.

## Decision

### 1. Self-heal of a failed monitor session (amends ADR-940 §3)

- The rule "a session this placement started that `failed` is not placed again" is replaced by a backoff and a cap (`agent_hub.monitorops.placement`):
  - `n` = the main sessions of the task whose first transition reason is `monitor` and that were created within the last hour, `k` = those of them that `failed`.
  - `n >= 3` (`RESTART_CAP`): nothing is placed; the window moves on, so a later hour places again.
  - After a monitor placement that ended `failed`, the next waits until its end (`hub.session.ended_at`, its creation without one) plus `120 s * 2^(k-1)` (`BACKOFF_BASE_S`).
  - A session that failed with any reason (`stalled`, a VM that did not start, a lost device, ...) counts the same.
- Every other rule stays: no placement after a person's stop (`failover.held`), for a closed task, a mode that is off or a paused monitor, or while the newest main session has not ended.
- **Restart prompt**: a placement after a main session that `failed` (any one, not only one this placement started) is a restart.
  The hub orders one platform prompt for the new session (`hub.monitor_message`, channel `session`): "The monitor stalled at <time of the failure, UTC>; resume the monitor and check the gap since the last successful run at <last_ok_at or never>."
  It goes through the hub's notices of the kind `monitor` (ADR-1316 P4), which every runner already hands to `session_id`: listed only to the device on which the new session is live, with its own stable `prompt_id`; its `delivered` is stored once.
  No runner change is needed.
  The sweep tells that device with `notice_now` while the prompt is open.
  A session that ended before it took the prompt never takes it; the row stays (E-66).
- A restart is audited `monitor.restart` (the new and the failed session, the failure's reason, the attempt within the hour, the prompt).
  A placement after a session that ended normally is no restart and gets no prompt.

### 2. The dead-man alert straight to Telegram (amends ADR-940 §7)

- **Down** (`agent_hub.monitorops.deadman`, in the transaction of the monitor's sweep, after the placement): the mode is on, the task not closed, the check has a version, a person has not paused the monitor, and no run succeeded for longer than `rules.stale_after(interval)` (max(3 × interval, 600 s); 15 minutes for #1635).
  That time counts from `last_ok_at`, else from the first published check version (else the monitor's creation), and never from before a person's resume (`cap_since`).
  A pause of a cap (`wake_cap`, `cost_cap`) counts as down.
- **Messages**, German and plain, ordered by the hub:
  - up -> down: `Monitor #<n> läuft seit <HH:MM Europe/Zurich of the time counted from> nicht mehr: <Grund>. Neustart <läuft|gescheitert>.`
  - while down: nothing more, except once when the restart state goes from `läuft` to `gescheitert`: `Monitor #<n>: Neustart gescheitert, bitte prüfen.` It does not go back to `läuft` while down.
  - down -> up by a successful run: `Monitor #<n> läuft wieder.`
  - A monitor that is no longer down without a successful run (a person paused or resumed it, its check lost its version) ends its told state without a message: the person acted on it.
- **Reasons**, without jargon:
  - the newest main session failed `stalled` -> `die Sitzung hängt`;
  - failed for want of a VM or device (`vm_start_failed`, `vm_set_aside`, `capacity_exhausted`, `device_*`, `unassigned`) or waiting unplaced -> `keine Maschine frei`;
  - paused `wake_cap` -> `zu viele Weckrufe, pausiert`; `cost_cap` -> `Tageskostengrenze erreicht, pausiert`;
  - a check that keeps failing (`degraded`) -> `die Prüfung schlägt fehl`; otherwise `keine Prüfung gemeldet`.
- **Restart state**: `gescheitert` when the hub places no further session by itself - the newest main session has ended and the cap of the hour is reached or a person stopped it, or the monitor is paused (a paused monitor wants no run, so no session is placed for it) -; else `läuft` (a placed session still starts or runs, or a placement can still come).
- **Told state** on `hub.monitor` (`down_since`: when the hub told the owner that the monitor is down; `down_restart`: `running` or `failed`), so nothing repeats while unchanged and a restart of the hub changes nothing.
- **Only with a hosted orchestrator**: the messages are ordered only for an owner who has one (`agent_hub.agents.hosted_rows.ROWS`), whose device holds the owner's bot; without one the in-app notification `monitor.alert` stays the owner's channel.
  The told state is kept all the same.
- **The task's number only**: the hub cannot read task titles (sealed, E-62), so a message names the number, a time and fixed words.
- The `stale` and `recovered` notices to the orchestrator stay as they are.

### 3. Delivery: the notice kind `telegram` (amends ADR-940 §8)

- `GET /v1/device/notices` lists the kind `telegram`: an owner's open messages, oldest first, to the device of `hosted.newest_main(owner)` **whatever that session's state** - the Telegram bridge on that device keeps serving the chat after the session ended (ADR-706 §10) -, `session_id` that session, `text` the hub's message, `covers` the message alone.
- `POST /v1/device/notices/{id}` with `kind` `telegram`: `delivered` (sent to at least one linked chat) sets the outcome once; `refused` with its code (`no_bot`, `no_linked_chat`, `token_revoked`, `send_failed`) is stored and not listed again; `held` (the bot's pause, a device that does not serve the channel now) leaves it listed.
  Another device or session is `404 not_found`.
- The runner (`agent_runner.notices.telegram`) sends the text as a fixed text (`agent_runner.telegram.inbound.send_fixed`) to every linked chat of the owner's bot - the owner of the bridge's row (`runner.telegram_poll`) whose session is the notice's session, only while this device serves that row - and respects the bot's pause after a `429`.
  No model turn takes part.
- A runner before this change does not know the kind: its parser leaves the notice out, and the message stays listed until the device runs the updated runner.
  Nothing is lost.

### 4. The test message

- `POST /v1/me/telegram/test` (`user`, the caller's own channel, audited `monitor.message`) orders one message `Testnachricht: Monitor-Meldungen kommen an.` through the same path (`task_id` NULL).
  At most one test message per owner is open (a repeat answers the open one and writes nothing); without a hosted orchestrator `409 conflict` (reason `no_orchestrator`).
- The agent tool adds `agent-platform telegram test` (row in `agent-parity.md`).

### 5. Records (amends ADR-940 §9)

- Hub migration `20261217171500_monitor_message` (requires `20261212065926_monitor_turn_end`; additive, so the previous hub code runs on the new schema):
  - `hub.monitor_message (id, task_id NULL, owner_id, channel telegram|session, event down|restart_failed|up|test|restart, text, session_id NULL, ordered_at, outcome NULL|delivered|refused, code, outcome_at, outcome_by)`, never deleted, the writer may select, insert and update; at most one open test message per owner (`monitor_message_test_open`).
  - `hub.monitor.down_since`, `hub.monitor.down_restart` (watched columns of the row history).
- Audit: `monitor.restart`, `monitor.message` (every order and every stored outcome).
- Plaintext (04-crypto.md §7): the hub's fixed texts with the task's number and times only, never content.

## Consequences

- A monitor whose session fails comes back by itself within minutes, at most three times an hour; a person no longer has to write to the task.
- The owner hears of a monitor that stopped within its stale time on Telegram, also when the hosted orchestrator's session does not run and no model is reachable; the alarm needs only the hub and the device that holds the bot.
- A restart wakes the model of the monitor's session once (the restart prompt); a normal placement still does not.
- The cap counts every monitor placement of the hour, also the ordinary ones after a session that ended normally; a monitor whose sessions end normally more than three times an hour waits for the window.

## Alternatives considered

- Keep the orchestrator notice as the only channel and restart the orchestrator's session: the alarm would still depend on a model turn, the failure this ADR answers.
- A second bot or a mail: a second channel to configure; the owner's bot and the device that holds it already exist (ADR-706).
- Unlimited restarts without a backoff: a session that fails at once would loop and use VMs and model access without end.
