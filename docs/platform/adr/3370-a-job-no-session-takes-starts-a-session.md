# ADR-3370: A job no session takes is told again and then starts a session

Status: Accepted (2026-12-27), on the owner's order of that day that no open pull request may rest; point 3 made exact on 2026-12-28 (DFXswiss/agent#3596, DFXswiss/agent#3607, DFXswiss/agent#3613).
Amended on 2026-12-30 by [ADR-3478](3478-review-1-then-the-light-checks-then-the-heavy-runs.md) point 9: no session is started or replaced for a job that stale facts hide (point 8).
Amended on 2026-12-31 by [ADR-4700](4700-a-turn-that-hangs-a-job-nobody-takes-and-a-review-without-a-device.md): a subagent no longer keeps the session (point 3), an operation of its own does for at most six hours, and a session whose turn hangs is replaced too.
It amends [ADR-1417](1417-coordinator-mode-the-pull-request-process-on-the-hub.md): its addendum "No silent stall" (the delivery wait and the wake) and the delivery of the job `hand_back`.

- [KONZEPT](../KONZEPT.md): [E-88](../KONZEPT.md#e-88), [E-76](../KONZEPT.md#e-76), [E-66](../KONZEPT.md#e-66), [E-87](../KONZEPT.md#e-87)
- Deviates from DESIGN.md: no
- Summary: The hub tells a device again of a job it did not deliver, at growing intervals and without an end.
  After one hour it replaces a resting main session that never took its job, and it starts a further session each time the one it started ended too.

(Numbered after its pull request, `adr/README.md`.)

## Context

- A job of the working mode `coordinator` was told to its device when it was ordered and once more after 15 minutes (`DELIVERY_BOUND`).
  After that nothing came any more.
- The hub started a main session only when the task's newest one had ended (`store.gone`), and only once per job (`Order.woken`).
- The failover moves the resting sessions of a device that is offline for 5 minutes, when another device can take them (`agent_hub.failover.sweep`).
  Two cases were left without an end:
  - The device is online and never takes the job, so the session stays `idle` or `suspended` and never counts as gone.
  - The session the hub started for the job ended too.
- The job `hand_back` had the same two gaps (`store._unconfirmed`).

## Decision

1. **The device is told again.**
   An undelivered job is told to the device of the task's newest main session after 15, 45 and 105 minutes and from there on every 120 minutes.
   The intervals are those of [ADR-3364](3364-a-job-nobody-works-on-is-ordered-again.md): 15, 30, 60, then 120 minutes.
   A hub that was down tells it once, not once for each interval it missed.
2. **A resting session is replaced.**
   A main session that is `idle` or `suspended` and has not taken its job one hour (`TAKE_WAIT`) after the order, or after it came to rest if that is later, ends as `stopped` with the reason `stalled`.
   It came to rest when its newest turn ended; a resume that fails does not restart the hour.
   A session the hub itself started for the job rests as long as point 6 says when that is longer: up to two hours.
   In the same transaction the hub starts the task's next main session, on another device where one can take it, else on the same one.
   Another device is one the failover may move the session to: from an organization's own device never a DFX device ([ADR-087](087-device-failure.md) section 3).
   One hour is the bound of [ADR-1517](1517-no-open-pull-request-without-a-working-session.md) for the next prompt to a session that did not react (`REPEAT_AFTER`).
3. **It stays** while one of these holds:
   - A subagent of the task runs, or an operation of it is pending, where the hub does not lead the workgroup.
     Where it leads, only a pending operation of the session itself counts, for at most six hours after the job was offered ([ADR-4700](4700-a-turn-that-hangs-a-job-nobody-takes-and-a-review-without-a-device.md) point 2).
   - The session holds its prompts on purpose: a credit or budget stop, or a wait for the model quota.
     A stop holds only while the credit or the day's budget is really used up, not by the reason that stays on the session.
   - Its device is below the minimum runner version for less than two hours (`outdated.GRACE`, [ADR-1299](1299-no-work-for-a-device-below-the-minimum-runner-version.md) section 3).
     The hub lists such a device no job until its runner is updated, and then the session takes the job in place.
   - It could not yet take the job for 15 minutes without a break (`DELIVERY_BOUND`, kept on the job as `able_since`).
     These minutes start again after each of the cases above and after an outage of the device of 15 minutes or longer, however old the order is.
     They also start again when the newest contact of the device a pass of the hub saw (`able_seen`) is more than 15 minutes old, because no pass ran or none saw the outage.
     While the device stays online, the contact the job keeps may be up to five minutes older than the newest one a pass saw (`SEEN_STEP`), so a gap from about ten minutes on can already start them again.
     The hub then cannot tell whether the session could take the job, and only breaks it saw count against a connection.
     The same holds after a job was hidden by stale facts for so long (point 8), because no pass judges the session meanwhile.
     A case above that began and ended between two judging passes, such as a short stop, is not seen and starts nothing again.
     The length of the outage decides, not the distance of two passes: a device that came back less than 15 minutes after that contact, and at most 15 minutes ago, keeps the minutes, also when it was lost again since.
     A resume alone keeps the minutes too (`resuming`), however long it takes, so one that fails again and again does not restart them.
     The passes go on judging the session during a resume: each of the cases above, a gap or an outage in it counts as in rest.
     Minutes that do not run yet start only in rest.
   - Its device is offline or connected less than 15 minutes ago.
     A runner that restarts, also for its update, fetches the job by itself soon after it connected.
     A connection that keeps breaking while the passes watch it holds the session at most two hours and 15 minutes after `able_since`.
   - No device can take a new session.
     The placement is decided before anything ends, and the next pass decides anew.
4. **Never two sessions.**
   The hub holds the task's prompt lock, the audit lock and the task's row, and locks every live session of the task.
   A lock that is held elsewhere is tried again by the next pass.
   A late report of the old session about the job is refused with `404`, because it is not the task's newest one any more.
   The report reads the newest session again under the audit lock, so one that waited while the session was replaced is refused too.
5. **No work is lost.**
   The new session continues from the old one's last checkpoint and takes over the prompts the old one did not deliver.
   The old session's device gets the hint `reconcile` and uploads its last checkpoint.
6. **A start that did not help is repeated.**
   When the session started for a job ended without taking it, the next one starts 30, 60 and then every 120 minutes after that end.
   With several jobs of the task the longest of their waits holds for all of them, but a job ordered after that end waits only its own ([ADR-3486](3486-every-pull-request-of-a-task-is-driven-in-parallel.md)).
   The first start keeps ADR-1517's 10 minutes after the end of the session (`GUARD_AFTER`).
7. The job `hand_back` follows the same rules.
8. **A hidden job starts and replaces no session.**
   While stale facts hide a job for the rows of the heavy runs from the device ([ADR-3478](3478-review-1-then-the-light-checks-then-the-heavy-runs.md) point 9), no session could take it.
   The hour of point 2 and the waits of points 1 and 6 go on, and the device is still told.
   The session is judged again by the first pass with fresh facts.

Each start writes its audit row with the reason `session_ended`, or `turn_hung` when it replaces a session whose turn hangs (ADR-4700 point 1).
Only the first telling writes one, with the reason `undelivered`.
There is no feature switch of its own: the rule holds for every task in the mode.

## Consequences

- Without any free device a job stays ordered, and its device is told every two hours.
  The first pass after a device is free starts the session.
- A session whose start always fails costs one start every two hours.
- The state of a job has two counters and two times more (`told`, `starts`, `able_since`, `able_seen` in the JSON of `hub.task_mode.driver_state`), written only when they are set.
- While the device stays online, `able_seen` moves at most every five minutes, so a session no device can replace costs one write in that time.
- No table, column, route or audit field changes.

## Alternatives considered

- **End the session as soon as its device is away**: it would cut off a session that is away for minutes, which the failover already moves.
- **Start a second session beside the resting one**: two sessions would work on the same branch.
- **A new reason for the end**: `stalled` already names a resting session that never takes its prompt (`agent_hub.failover.watchdog`), and a new one would change a contract for the same fact.
