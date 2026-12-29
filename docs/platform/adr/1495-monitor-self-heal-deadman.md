# ADR-1495: A monitor heals itself after a failed session, and its dead-man alert reaches the owner through the hosted orchestrator

Status: Proposed (2026-12-17); amends [ADR-940](940-monitor-mode.md) §3 (the placement of a monitor's main session), §7 (the monitor of the monitors and the notices to the orchestrator), §8 (routes) and §9 (records).
It also amends [ADR-371](371-stuck-tasks-the-platform-repairs-itself.md) §2: the watchdog's bounded exception for a `resuming` monitor session of an older runner whose runs report `ok` (§7 below).

- [KONZEPT](../KONZEPT.md): [E-76](../KONZEPT.md#e-76), [E-66](../KONZEPT.md#e-66), [E-62](../KONZEPT.md#e-62), [E-78](../KONZEPT.md#e-78), [E-88](../KONZEPT.md#e-88)
- Deviates from DESIGN.md: no
- Summary: The hub places a monitor's main session again after a session that failed, with a backoff and at most three placements per hour, and hands the new session one platform prompt that names the failure and the last successful run.
  When a monitor has had no successful run for its stale time, the hub orders one plain German message, which the owner's hosted orchestrator passes on to the user word for word through the existing notices of ADR-940 §7 and its Telegram channel.
  One more message tells when the restart failed for good, one when the monitor runs again; nothing repeats while the state is unchanged, and no message is superseded or dropped.
  While those notices wait and the orchestrator's newest main session has ended, the hub places that session again (backoff, at most three per hour).
  `POST /v1/me/telegram/test` orders a test message through the same path.
  The cause of the `failed (stalled)` endings is fixed in the runner (§7): a session resumed for a monitor run or a platform prompt (`wake_vm`) is `idle` once its agent is ready instead of staying `resuming` until the watchdog failed it; for a runner before that fix, the hub's watchdog keeps a `resuming` monitor session whose runs on it report `ok` for at most 3600 s.
  No new runner job, no runner version change.

(Numbered after its pull request, `adr/README.md`.)

## Context

- Monitor task #1635 (interval 300 s) on 2026-12-17: its main session stalled twice (a suspended session starts `resuming`, never finishes, and the hub fails it `stalled` after 20 minutes).
  The placement of ADR-940 §3 then placed one new session with the reason `monitor`; when that one failed too, its rule "a session this placement started that `failed` is not placed again" forbade any further placement.
  The monitor ran no check for six hours, until a person wrote to the task.
- The hub marked the monitor `stale` (audit `monitor.state` at 01:30 and 10:43 UTC) and ordered `hub.monitor_notice` rows, but those are listed only while the owner's hosted orchestrator's newest main session is live.
  It was not, and nothing placed it again: the last delivered notice was of 2026-12-16 12:50 UTC, and the owner heard nothing on Telegram.
  The root cause on the Telegram side is that missing placement, not the path itself.

## Decision

### 1. Self-heal of a failed monitor session (amends ADR-940 §3)

- The rule "a session this placement started that `failed` is not placed again" is replaced by a backoff and a cap (`agent_hub.monitorops.placement`):
  - `n` = the main sessions of the task whose first transition reason is `monitor` and that were created within the last hour, `k` = those of them that `failed`.
  - `n >= 3` (`RESTART_CAP`): nothing is placed; the window moves on, so a later hour places again.
  - After a monitor placement that ended `failed`, the next waits until its end (`hub.session.ended_at`, its creation without one) plus 30 s, 120 s, then 600 s for the first, second and every further failed one (`BACKOFF_SECONDS[k - 1]`, `placement.backoff`).
  - A session that failed with any reason (`stalled`, a VM that did not start, a lost device, ...) counts the same.
- **Relation to the hub's automatic next attempt** (`agent_hub.sessions.recovery`, ADR-371 §1):
  - The numbers are recovery's own: `RESTART_CAP` is `recovery.MAX_ATTEMPTS` (3) and `BACKOFF_SECONDS` is `recovery.BACKOFF_SECONDS` (30, 120, 600 s), so both paths give up and space their attempts alike.
  - Recovery itself is not used, and its counting is not either: recovery repeats only an unanswered instruction of a failed session and starts no attempt when none is left, which is exactly why monitor #1635 got none.
  - A monitor needs a session without an instruction, and recovery counts attempts in a row since the last session a person caused, while a monitor's sessions have no person.
  - So the placement counts its own placements of the last hour (`WINDOW`), a deviation from recovery's counting with that reason.
- Every other rule stays: no placement after a person's stop (`failover.held`), for a closed task, a mode that is off or a paused monitor, or while the newest main session has not ended.
- **Restart prompt**: a placement after a main session that `failed` (any one, not only one this placement started) is a restart.
  The hub orders one platform prompt for the new session (`hub.monitor_message`, channel `session`): "The monitor stalled at <time of the failure, UTC>; resume the monitor and check the gap since the last successful run at <last_ok_at or never>."
  It goes through the hub's notices of the kind `monitor` (ADR-1316 P4), which every runner already hands to `session_id`: listed only to the device on which the new session is live, with its own stable `prompt_id`; its `delivered` is stored once.
  The sweep tells that device with `notice_now` while the prompt is open.
  A session that ended before it took the prompt never takes it; the row stays (E-66).
- A restart is audited `monitor.restart` (the new and the failed session, the failure's reason, the attempt within the hour, the prompt).
  A placement after a session that ended normally is no restart and gets no prompt.

### 2. The dead-man alert through the hosted orchestrator (amends ADR-940 §7)

- **Down** (`agent_hub.monitorops.deadman`, in the transaction of the monitor's sweep, after the placement): the mode is on, the task not closed, the check has a version, a person has not paused the monitor, and no run succeeded for longer than `rules.stale_after(interval)` (max(3 × interval, 600 s); 15 minutes for #1635).
  That time counts from `last_ok_at`, else from the first published check version (else the monitor's creation), and never from before a person's resume (`cap_since`).
  A pause of a cap (`wake_cap`, `cost_cap`) counts as down.
- **Messages**, German and plain, ordered by the hub:
  - up -> down: `Monitor #<n> läuft seit <HH:MM Europe/Zurich of the time counted from> nicht mehr: <Grund>. Neustart <läuft|gescheitert>.`
  - while down: nothing more, except once when the restart state goes from `läuft` to `gescheitert`: `Monitor #<n>: Neustart gescheitert, bitte prüfen.`
    It does not go back to `läuft` while down.
  - down -> up by a successful run: `Monitor #<n> läuft wieder.`
    The hub decides it from why the monitor is no longer down (`deadman.recovered`: not paused by a person, its check has a version, and its newest successful run, not before a person's resume, is within the stale time), never by comparing `last_ok_at` with `down_since`: a run reported just before the sweep told the monitor down still ends the episode with this message.
    That run must also be a newer one than the hub knew when it told the monitor down: `last_ok_at` is distinct from the told `down_ok_at`.
  - A monitor that is no longer down without a newer successful run (a person paused or resumed it, raised its interval, or its check lost its version) ends its told state without a message: the person acted on it.
- **Reasons**, without jargon:
  - the newest main session failed `stalled` -> `die Sitzung hängt`;
  - failed for want of a VM or device (`vm_start_failed`, `vm_set_aside`, `capacity_exhausted`, `device_*`, `unassigned`) or waiting unplaced -> `keine Maschine frei`;
  - paused `wake_cap` -> `zu viele Weckrufe, pausiert`; `cost_cap` -> `Tageskostengrenze erreicht, pausiert`;
  - a check that keeps failing (`degraded`) -> `die Prüfung schlägt fehl`; otherwise `keine Prüfung gemeldet`.
- **Restart state**: `gescheitert` when the hub places no further session by itself - the newest main session has ended and the cap of the hour is reached or a person stopped it, or the monitor is paused (a paused monitor wants no run, so no session is placed for it) -; else `läuft` (a placed session still starts or runs, or a placement can still come).
- **Told state** on `hub.monitor` (`down_since`: when the hub told the owner that the monitor is down; `down_restart`: `running` or `failed`; `down_ok_at`: the monitor's `last_ok_at` at that time, NULL without a successful run), so nothing repeats while unchanged, a restart of the hub changes nothing, and `up` is told only for a newer successful run.
  When the monitor may no longer run (its mode off, its task closed) the sweep clears the told state (`store.end_orphans`): a monitor switched on again while still without a run is told down once more.
- **Delivery** through the existing path of ADR-940 §7 (`hub.monitor_message`, channel `orchestrator`):
  - The messages are ordered only for an owner who has a hosted orchestrator (`agent_hub.agents.hosted_rows.ROWS`); without one the in-app notification `monitor.alert` stays the owner's channel.
    The told state is kept all the same.
  - `GET /v1/device/notices` lists an owner's open messages with the owner's monitor notices, in one prompt of the kind `monitor` to the orchestrator's newest main session while it is live, in the order of their time (`agent_hub.monitorops.notices.listed`).
    Each message is one line: `Pass this message to the user word for word, nothing else: «<text>»` (`agent_hub.notices.monitor.MESSAGE`).
    The orchestrator's answer goes to the owner's linked chats through the mirror of its Telegram channel (ADR-706); the hub never sends a text to Telegram itself.
  - `POST /v1/device/notices/{id}` with `delivered` for that prompt (the messages' IDs in `covers`; the key may be a notice or a message) sets each listed message `delivered` once, audited `monitor.message`.
  - **Never superseded**: the messages live in their own table.
    A newer notice of the task (for example `turn_end`) never takes a message's place, and a message never takes a notice's; each message is handed on its own line, in the same prompt as the others or in a later one, and none is dropped (E-66).
- **The task's number only**: the hub cannot read task titles (sealed in the event `task.meta`, [04-crypto.md](../spec/04-crypto.md) §4.3 and §7), so a message names the number, a time and fixed words.
- The `stale` and `recovered` notices to the orchestrator stay as they are.

### 3. The orchestrator is placed again for waiting notices (amends ADR-940 §7)

- Notices and messages are listed only while the newest main session of the owner's hosted orchestrator is live, and before this change nothing placed an ended one again.
- The monitor sweep (`agent_hub.monitorops.orchestrator`, after the monitors' own transactions) places a new main session of the owner's hosted orchestrator (the one `GET /v1/me/orchestrator` names) when the owner has an undelivered notice or an open orchestrator message and that session has ended (`stopped` or `failed`).
  It uses the ordinary path (`create_main_session`, the scheduler's decision), with the start reason `monitor_notice`, no prompt and no `triggered_by`.
  Like every other placement of a main session it takes only a device that runs the orchestrator's program (since 2026-12-29).
  Once it is live, the listing above delivers.
- Not placed: for a closed orchestrator task; after a session a person stopped (`failover.held`); at the cap of three such placements of the task within the hour; before 30 s, 120 s, then 600 s after such a placement that ended `failed` (`placement.backoff`, the numbers of `agent_hub.sessions.recovery`) - the rules of §1.
- Recovery does not fit here either: the orchestrator's session is placed without an instruction to repeat, and its cap counts this reason's placements of the hour, not attempts in a row since a person's session (§1).
- Each placement is audited `monitor.orchestrator` (the new and the ended session, the ended one's state and reason, the attempt within the hour).
- The test route (§4) places it the same way at once.
- A device below the minimum runner version (ADR-1299) lists no notice and no message; its resting hosted orchestrator session moves to a compliant device when its owner has an undelivered notice or an open orchestrator message (`agent_hub.failover.outdated.NOTICES` counts both).

### 4. The test message

- `POST /v1/me/telegram/test` (`user`, the caller's own channel, audited `monitor.message`) orders one message `Testnachricht: Monitor-Meldungen kommen an.` through the same path (`task_id` NULL), tells the device of the caller's live orchestrator session (`notice_now`) and, while that session has ended, places it again as in §3.
  At most one test message per owner is open (a repeat answers the open one and writes nothing); without a hosted orchestrator `409 conflict` (reason `no_orchestrator`).
- The agent tool adds `agent-platform telegram test` (row in `agent-parity.md`).

### 5. No new runner job (E-62, E-78, E-88)

- A first draft let the device that serves the owner's Telegram channel send the hub's texts with the bot token, as a new notice kind `telegram`.
  That would give the runner a new job with a token in plaintext, which the named, open deviation of [ADR-706](706-telegram-channel-of-the-hosted-orchestrator.md) (variant A, decided 2026-12-15; [KONZEPT](../KONZEPT.md) part D, row "E-62 Telegram-Brücke des gehosteten Orchestrators") does not cover and E-62, E-78 and E-88 forbid widening.
- So the runner gets no new job (its only change is the bug fix of §7): the restart prompt and the dead-man messages go through the notice kind `monitor`, which every runner of ADR-1316 P4 already hands to a session, and the text reaches Telegram only as the orchestrator's own answer through the existing mirror.
  `RUNNER_VERSION` and its minimum stay.
- The price: a message needs a live orchestrator session and its model turn.
  §3 places the session; a turn that fails leaves the message open and listed (E-66).

### 6. Records (amends ADR-940 §9)

- Hub migration `20261217171500_monitor_message` (requires `20261212065926_monitor_turn_end`; additive, so the previous hub code runs on the new schema):
  - `hub.monitor_message (id, task_id NULL, owner_id, channel orchestrator|session, event down|restart_failed|up|test|restart, text, session_id NULL, ordered_at, outcome NULL|delivered, outcome_at, outcome_by)`, never deleted, the writer may select, insert and update.
    At most one open test message per owner (`monitor_message_test_open`); the open orchestrator messages per owner are indexed (`monitor_message_orchestrator_open`).
  - `hub.monitor.down_since`, `hub.monitor.down_restart`, `hub.monitor.down_ok_at` (watched columns of the row history; `monitor_down_told`: `down_since` and `down_restart` are set together, `down_ok_at` only while they are).
- Audit: `monitor.restart`, `monitor.message` (every order and every delivery), `monitor.orchestrator` (every placement of §3).
- Plaintext (04-crypto.md §7): the hub's fixed texts with the task's number and times only, never content.

### 7. The cause of the `failed (stalled)` endings: a resume for a wake never left `resuming`

- **Evidence** (hub audit, 2026-12-17):
  - Monitor task #1635: `suspended` 00:55:13 -> `resuming` 00:55:28 (reason null) -> `failed stalled` 01:15:36; `suspended` 10:12:54 -> `resuming` 10:13:21 -> `failed stalled` 10:33:22; the same at 20:38 and 21:55 UTC.
    The monitor's runs on the same session kept reporting `ok` while it was `resuming` (last operation 21:50:53, `SessionEnd` 21:55:39).
  - Main session 01a28583 (no monitor): `idle` 19:51:47 -> `suspended` 20:21:52 -> `resuming` 20:33:53 (reason null, when its subagent's turn ended) -> `failed stalled` 20:53:55; neither `prompt_delivering` nor `working` was recorded after the resume.
  - So not an idle session is judged stalled: a resumed session stays `resuming`, and the watchdog (`agent_hub.failover.watchdog`, `MAX_SECONDS['resuming']` 1200 s) fails it after 20 minutes although its VM works.
- **Cause** (runner):
  - A resumed session never enters the start chain again: the runner's transition rule (`agent_runner.sessions.records.allowed`, the hub's `derive.TRANSITIONS`) refuses `resuming` -> `prompt_delivering`, so the guest's report that the resumed agent is ready is no transition.
  - Such a session leaves `resuming` only when a prompt is accepted (`working`), or - for a resume whose `resume_reason` is in `records.WAKE_REASONS` (a person's terminal `terminal_wake`, ADR-544; a Telegram text `telegram_wake`, ADR-706) - by the journal, which makes it `idle` once the agent is ready (`sessions.journal._apply_state`).
  - `agent_runner.prompts.wake.wake_vm` resumed a suspended session with no reason: for a monitor run (`monitor.runs`, which brings no prompt at all), a working mode's wake (`modes.drivers`) and a wake for a subagent or an operation (`pings.wake`).
    For a monitor run nothing could ever move the session on: proven by the test below.
    For a platform prompt the session left `resuming` only if that prompt was accepted; when its hand-over failed or the guest refused it, the session stayed `resuming`, and `pings.wake` never retried it (its candidates are `idle` or `suspended` sessions only).
    Which of the two happened to session 01a28583 cannot be read now: the platform has no login at the log store, and the audit holds neither.
- **Fix** (runner, a bug fix of existing behaviour, no new coordination, E-78): `wake_vm` resumes with the reason `platform_wake` (`records.PLATFORM_WAKE`), which is in `records.WAKE_REASONS`.
  The journal makes the session `idle` once its resumed agent is ready; a platform prompt the guest types then begins its turn (`idle` -> `working`), a refused or lost one leaves the session `idle`, where `pings.wake` hands it over again, and the idle rule suspends it later as any idle session.
  The `resuming` transition names `platform_wake` to the hub, which accepts every reason of the form (ADR-706 did the same for `telegram_wake`).
  Test: `tests/platform/runner/prompts/test_terminal.py::test_a_session_resumed_by_wake_vm_is_idle_once_its_agent_is_ready` (the real resume through the guest double and the real journal; without the fix the session stays `resuming` after the ready report).
- **A resume that reached no guest** (runner, a bug fix of the same path): `wake_vm` resumed through `Resumer.resume`, so a resume that answered `retry` before its request went to a guest (`unsent`) left the session `resuming` after moving it from `suspended`.
  `pings.wake` never retried it (its candidates are `idle` or `suspended`), and the session waited 1200 s for the hub's watchdog.
  `wake_vm` now resumes through `Resumer.wake` with the reason `platform_wake`, which puts such a session back to `suspended`, as it already did for a person's terminal; a resume whose request went out keeps `resuming` for the guest's ready report.
  Test: `test_terminal.py::test_a_wake_vm_resume_that_reached_no_guest_goes_back_to_suspended` (fails without the fix).
- **Runner version** (E-89): not raised for either runner fix.
  The hub needs nothing an older runner does not carry out: it accepts the reason, and its guard below covers an older runner's monitor sessions until the runner is updated; an older runner keeps the former behaviour for the wakes of `pings.wake` and `modes.drivers` and for a resume that reached no guest.
  Neither fix depends on the hub.
- **Hub guard** (`agent_hub.failover.watchdog.monitor_runs`), only for the resumes of older runners: the watchdog does not fail a `resuming` main session of an active monitor whose newest transition is a `resuming` without a reason (a runner before this fix).
  It holds only while a run of that monitor on that very session was reported `ok` after the resume began and within the last `MAX_SECONDS['resuming']`, while no prompt of the queue routed to the session is still undelivered (`watchdog.undelivered_since`), and at most `GUARD_FACTOR` x `MAX_SECONDS['resuming']` (3600 s) after the resume began.
  A fixed runner also resumes without a reason, for a prompt of the queue (a person's prompt to a suspended session); that resume waits for the prompt's delivery, so a session holding an undelivered prompt is never guarded, while an older runner's `wake_vm` resume for a monitor run carries none and stays covered.
  A run needs only the VM, not the agent, so ok runs never prove the agent ready: the guard is bounded, and a fixed runner's wake carries `platform_wake`, so a `resuming` of it that does not end is a real stall.
  A real stall - a named resume past 1200 s, a resume for an undelivered prompt past 1200 s, a resume past 3600 s, runs that stop reporting `ok` for 1200 s, or the monitor's mode off - is failed `stalled` as before, and the automatic next attempt (ADR-371 section 1) and the monitor's placement (§1) heal it.
  Test: `tests/platform/hub/failover/test_watchdog.py::test_a_resume_for_a_queued_prompt_with_ok_runs_is_a_real_stall` (a person's prompt routed to the suspended monitor session, `resuming` without a reason, `ok` runs every 5 minutes: failed `stalled` at 1200 s; fails without the fix).

#### Addendum of 2026-12-26: the callers beside `wake_vm`

- **Evidence** (hub audit, 2026-12-26 UTC): three main sessions went `suspended` -> `resuming` with a null reason and were failed `stalled` by the watchdog about 20 minutes later:
  - 01a2b35a: `resuming` 18:46:08, one second after `pr.conflict` `detected` of its task, `stalled` 19:06:34; no next attempt had started when the audit was read;
  - 01a2b200: `resuming` 18:43:16, `stalled` 19:03:30, followed by a next attempt at once;
  - 01a2b319: `resuming` 18:42:48, `stalled` 19:02:59, followed by a next attempt at once.
  - What resumed the second and the third is not in the audit, so only the first is tied to a notice.
- **Cause** (runner): the fix above covered `wake_vm` only.
  - The conflict watch (`github.watch._hand`) and the merge obligation (`contexts.obligations.notify`) resumed a `suspended` session without a reason and then held their notice back, because a `resuming` session takes none.
    No later round takes a `resuming` session either, and without a wake reason the ready report is no transition: every such resume of a session without another prompt ended `stalled`.
  - The fix order (`github.autofix`) and the continuation after a model error (`model.retry`) hand their prompt over right after the resume, so their session stayed `resuming` only when that hand-over failed; the next run of `model.retry` then also dropped the continuation.
  - `agent-platform diagnose` judged a `resuming` session only by a prompt waiting in the hub's queue, and a runner's notice is in no queue, so it answered `task_running`.
- **Fix** (runner, a bug fix of existing behaviour, no new coordination, E-78): these four resume with the reason `platform_wake`, so the journal makes the session `idle` once its agent is ready, and the next round hands the notice over.
  - The watch and the obligation resume without the session's lock, so an instruction never waits for a VM start; `prompts.wake.wake_aside` does that.
  - Because of that, two callers can resume one session at once.
    `Resumer.resume` therefore runs one attempt per session at a time and leaves a session that came back meanwhile alone.
    A failed resume puts the session back to `suspended` only when this process moved it to `resuming` and no request went to a guest since, so it never undoes one that succeeded.
  - `model.retry` keeps its continuation due while the session is `resuming`.
  - Unchanged: the prompt queue's resume and the continuations of a credit or model pause (`billing.pause`, `model.fallback`), which take a `resuming` session again in their next round.
    A prompt that falls away after such a resume has its own rule, the addendum of 2026-12-27 below.
- **The bound stays** the watchdog's `MAX_SECONDS['resuming']` (1200 s): a resume that does not end is failed `stalled`, and the automatic next attempt takes an instruction that is still open.
  A notice is in no queue; a next attempt gets it only when the hub's own state of the pull request or obligation orders it again.
- **`diagnose`** names a session that is `resuming` for more than 600 s `session_resume_stuck`, which is not healthy, also when no prompt waits.
- **Tests**: `tests/platform/runner/prompts/test_platform_turns.py::test_a_session_resumed_for_a_notice_leaves_resuming_and_takes_it` (the real resume and the real journal, for the watch and the obligation), `::test_a_notice_whose_resume_reached_no_guest_is_tried_again`, `::test_two_resumes_of_a_session_never_undo_each_other` and `::test_a_delayed_resume_leaves_a_session_that_came_back_alone`;
  `tests/platform/runner/model/test_retry.py::test_a_continuation_that_failed_after_the_resume_is_handed_once_the_session_is_idle`;
  `tests/platform/tool/test_setup.py::test_diagnose_a_session_that_does_not_come_back`.
- **Runner version** (E-89): not raised, for the reason given above.

#### Addendum of 2026-12-27: a prompt that falls away after its resume

- **Cause** (runner), read from the code: a session resumed for a prompt of the queue, or a subagent resumed for an instruction, carries no reason and leaves `resuming` only when that prompt is accepted.
  - When the guest refused the prompt, or it was withdrawn or routed to another session, no later round took the session, because it had no open prompt, and the watchdog failed it after 1200 s.
  - The same happened when the prompt was withdrawn while its resume was still being tried again and no request had gone to a guest.
  - A second caller that had read the session `suspended` and began after another one's resume had succeeded, but before the agent was ready, sent the guest a second request; an `id_conflict` answer to it failed the session.
- **Fix** (runner, a bug fix of existing behaviour, no new coordination, E-78):
  - The journal notes the ready report of such a session on its row (`resume_reason` `agent_ready`, `records.AGENT_READY`); this is no transition, and the hub sees nothing new.
  - `Resumer.rest`, called by each round of the prompt delivery and each tick of the subagent controller, takes the `resuming` sessions with nothing to deliver.
    After 30 s (`resume.REST_S`) one whose agent is ready becomes `idle`, or `suspended` when its VM stopped since, and one for which no request went to a guest goes back to `suspended`.
    The 30 s are a grace period: a continuation of a credit or model pause, which is in no queue, as a rule begins its turn first.
  - An instruction a subagent's guest took and refused later (`prompt_refused` `delivery_failed`) ends without a turn (`instructions.refused`).
    Before, it stayed open, so the subagent never rested and no later instruction was handed over.
    When the subagent accepts it after all (the runner restarted and registered it again before it read the refusal), the instruction is open again and its turn's answer is its result, also for a parent on another device (`instructions.accepted`).
    A first prompt refused while the subagent still starts is left to the watch over starts, as before.
    The parent is pinged and reads `texts.NOT_TAKEN` as the result; a parent on another device reads an empty result, also when a person types into the subagent afterwards (`remote.NO_ANSWER`).
  - `Resumer.resume` answers `resumed` without a request to a caller that read the session `suspended` after another attempt of this process resumed it, or `retry` while the orchestrator's gate holds its prompt (`orchestrator.gate.waking`).
    A caller that read it `resuming` still sends one, because it wants a prompt the guest lost handed over again.
- **What stays with the watchdog**: a request that went out and an agent that never reports ready.
  So does a session whose runner restarted before any request went out and whose prompt was then withdrawn: which requests went out is known in memory only.
- **Tests**: `tests/platform/runner/prompts/test_resume_rest.py` and `tests/platform/runner/subagents/test_turns.py::test_a_child_whose_instruction_the_guest_refuses_leaves_resuming`.
  The later refusal: `test_turns.py::test_an_instruction_the_agent_did_not_take_ends_without_a_turn`, `::test_an_instruction_taken_after_a_refusal_has_its_own_answer` and `test_remote.py::test_the_childs_device_marks_an_instruction_the_agent_did_not_take`.
- **Runner version** (E-89): not raised, for the reason given above.

## Consequences

- A monitor whose session fails comes back by itself within minutes, at most three times an hour; a person no longer has to write to the task.
- The owner hears of a monitor that stopped within its stale time plus the start of an orchestrator session, also when the orchestrator's session had ended: the hub places it again.
- The alarm still needs a model turn of the orchestrator; a message that waits for one is never lost, and the next live session takes it.
- A restart wakes the model of the monitor's session once (the restart prompt); a normal placement still does not.
- The cap counts every monitor placement of the hour, also the ordinary ones after a session that ended normally; a monitor whose sessions end normally more than three times an hour waits for the window.
- An owner whose notices wait keeps a hosted orchestrator session running; a person's stop is respected.

## Alternatives considered

- The runner sends the hub's text with the bot token (notice kind `telegram`): independent of a model turn, but a new runner job with a token in plaintext (§5).
- A second bot or a mail: a second channel to configure; the owner's orchestrator and its Telegram channel already exist (ADR-706).
- Unlimited restarts without a backoff: a session that fails at once would loop and use VMs and model access without end.
- The hub's automatic next attempt (`agent_hub.sessions.recovery`) for the monitor's session: it repeats only an unanswered instruction and counts attempts since a person's session, and a monitor's session has neither (§1); its numbers are reused.
- An own doubling backoff (`120 s * 2^(k-1)`, an earlier draft): a second spacing next to recovery's without a reason to differ.
