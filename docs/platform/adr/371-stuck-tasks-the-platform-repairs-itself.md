# ADR-371: Stuck tasks – the platform starts its own failures again and bounds every transitional state

Status: Accepted (2026-12-01)
Changed 2026-12-02 by [ADR-484](484-cloud-task-window.md): the local session of ADR-308 is removed, so neither the automatic attempt nor the watchdog excludes it any more.
Amended by [ADR-636](636-the-agent-acts-as-the-agent-of-its-task.md) (2026-12-05, [E-72](../KONZEPT.md#e-72)): no person acts in a turn any more.
A continuation (section 3, the Summary's last sentence) still keeps the person of the interrupted turn and whether that turn was typed, for the audit only (`credentials.acting.continue_turn`); its access follows the task, so a continuation without a person keeps the same access, and `acting.NO_ACTOR` is removed.
Amended by [ADR-1495](1495-monitor-self-heal-deadman.md) (section 7): the watchdog of section 2 keeps a `resuming` monitor session of an older runner whose runs on it report `ok` for at most 60 min.
Amended (2026-12-27, #3392), section 1: the cause of a sign-in the platform could not use holds for both agent programs: `model_access_unavailable`, and `combination_unavailable` with the detail `credential` of a pinned task, when the owner holds a credential that serves the task (`agent_hub.sessions.model_kinds`).
Amended by [ADR-2928](2928-a-device-takes-work-by-what-its-disk-really-holds.md) (2026-12-26, addendum below): a start that gets no VM goes on on another device within minutes, and a subagent whose start stalls gets a next attempt.
Amended by [ADR-4588](4588-resting-sessions-give-way-and-a-start-waits-for-room.md) (2026-12-30): a placed test run or work VM asks a device with repeated start failures last and does not leave it out.
Amended by [ADR-4685](4685-the-end-or-the-loss-of-a-step-wakes-its-task-once.md) (2026-12-31): a resting session with open work below it gets its last instruction again for every cause of section 1, and also when its device failed; a task whose working mode has a driver of its own stays as it was.

- [KONZEPT](../KONZEPT.md): [E-19](../KONZEPT.md#e-19), [E-05](../KONZEPT.md#e-05), [E-02](../KONZEPT.md#e-02)
- Deviates from DESIGN.md: no
- Summary: A main session that fails for a reason the platform is responsible for (its VM, sandbox, agent or guest did not come up or went away, the runner restarted, the prompt did not arrive, the model sign-in could not be used, or the new watchdog ended it in a transitional state) is started again by the hub with the unanswered instruction, at most three times in a row with growing waits (30 s,
  2 min, 10 min) and a visible note; only then is the task stuck.
  Every transitional state (`requested` on a device, the start chain, `resuming`, `stopping`) has a maximum duration; a session that stays longer is ended `stalled` and its device stops it; a prompt that waits more than 5 minutes undelivered for an idle or suspended session is delivered by a new attempt at once;
  a session whose agent unit no longer runs in its VM ends `agent_exited` within about 30 seconds (the runner reads the units past the guest) and is started again.
  A continuation the runner writes after a refused model access keeps the person of the interrupted turn, so GitHub actions of that person's instruction are not refused after it

Implements HOT-51, stage 1 (points 1, 2 and 7 of the owner's instruction), with [E-19](../KONZEPT.md#e-19) (exclude the
class, not the case), [E-05](../KONZEPT.md#e-05) (what is missing is done, not explained) and
[E-02](../KONZEPT.md#e-02) (say clearly instead of failing silently).
Builds on ADR-049/ADR-075 §7 (the hub's next
attempt after a capacity refusal, `session.not_before`), ADR-079 §4 (the attempt after the owner connected model
access), ADR-087 (device failure: `failover_of`, `redeliver_event_id`, `restore_object`, the restart path), ADR-083
(ordered prompt routing), ADR-070 with its addendum HOT-28 (continuations of the platform keep the person of the turn)
and HOT-44 (the runner's resync after a refused transition).
Not in this ADR: the situation "Steckt fest" with its reason
and the action "neu starten" (point 5), the measured values and alarms (point 6) and the end of old agent processes in
the VMs (point 4) follow in stage 2; booking finished tasks as finished and the situations "Wartet auf Merge", "Bei
einer Person", "Wartet auf Antwort" and "Fertig" are HOT-53's; the duration of `prompt_delivering` (point 3) is
HOT-42's.

## The owner's words (2026-12-01)

- The overview "Alle Tasks" showed "75 Kein Agent – Steckt fest oder ist fertig und nicht abgeschlossen, davon 13
  stecken fest", and the owner wrote: "kümmere dich bitte um jeden einzelnen agent der feststeckt".
- The owner's rule of the same day: "wenn es irgendwo zu überlastungen kommt dann ist es ein bug".
  That someone has to
  restart stuck agents one by one by hand is the same bug.
- Point 1: "Scheitert eine Sitzung aus einem Grund, den die Plattform zu verantworten hat (`agent_start_failed`,
  `guest_unreachable`, `model_access_unavailable`, Neustart des Runners, verlorene Modell-Anmeldung), startet die
  Plattform sie selbst neu und stellt den letzten unbeantworteten Prompt wieder zu.
  Mit Grenze gegen Schleifen
  (Anzahl, Abstand) und sichtbarem Vermerk in der Aufgabe.
  Erst wenn das nicht hilft, gilt die Aufgabe als
  festsitzend."
- Point 2: "`requested`, `vm_assigning`, `vm_ready`, `starting`, `resuming`, `prompt_delivering` und `stopping` haben
  je eine Höchstdauer.
  Wird sie überschritten, greift Punkt 1.
  Eine Aufgabe in einem solchen Zustand zählt in der
  Übersicht nicht als „Läuft“."
- Point 7 (addendum after the task "PRD-Betrieb der Passkey-Wallet"): "Setzt die Plattform eine Sitzung selbst fort
  (Wiederanlauf, Neustart des Runners, erneute Zustellung, selbsttätiges Wiederanstossen aus Punkt 1), bleibt die
  handelnde Person erhalten.
  Massgeblich ist die Person, deren Anweisung die Sitzung gerade ausführt.
  GitHub-Aktionen
  dieser Anweisung dürfen nach einer Fortsetzung nicht abgelehnt werden, und niemand muss die Anweisung noch einmal
  schreiben."
- On point 3: the fixed queues found in the review of #354 (`STARTS_AT_ONCE`, `WRITE_WAIT_S`) are HOT-42's; "Baue das
  nicht doppelt: Liefere Punkt 1, 2 und 7 zuerst und miss Punkt 3 nach deren Merge nur noch nach."

## Context

What the owner restarted by hand on 2026-12-01, and what each case needed:

| Cases | Failure | What was missing |
| --- | --- | --- |
| 6 tasks of 27./28.11. | `guest_unreachable` (the session VM failed) | 5 were done (pull request merged) or replaced and still showed "stuck" (point 5, stage 2); 1 needed a new start |
| 1 task of 30.11. | `model_access_unavailable` | a new start; the owner held a model credential, the platform could not use it |
| 6 tasks of 1.12., 17:29–18:16 CET | `agent_start_failed` during the runner's outage | the instruction never reached the agent; sent again unchanged |
| 1 task | `starting` for 7.5 hours (session `resuming`, two prompts unanswered), counted as "running" | stop and a new prompt |
| task "PRD-Betrieb der Passkey-Wallet" | after "OAuth token revoked" the platform continued the turn; `github_not_connected` for branch, commit, pull request | the owner had to write the instruction again |

What existed (and is reused, not duplicated):

- **The hub's next attempt** (`agent_hub.sessions.retry`, ADR-049, ADR-075 §7): for `capacity_exhausted` only; a new
  main session whose first transition `requested` carries the reason, takes over the undelivered prompts
  (`prompts.RETRY_REASONS`), may wait (`session.not_before`, honoured by `scheduler.reschedule`).
- **Model access** (`agent_hub.sessions.model_retry`, ADR-079): `model_access_unavailable` gets that attempt only when
  the owner stores a credential after the failure; a failure with a credential already stored stayed `failed`.
- **Device failure** (ADR-087): `failover_of`, `redeliver_event_id` (the interrupted instruction delivered once more)
  and `restore_object`; the successor after a restart (`device_shutdown`, `guest_unreachable`) only for a session the
  sweep had marked interrupted (its device away for more than 300 s).
  A runner restart within that time, a VM that
  died while its device stayed online, a failed agent start: the task stayed `failed` with "Retry".
- **HOT-44**: the runner's full state after a refused transition.
  **HOT-28**: continuations of the runner keep the
  acting person (credit, model switch, rate-limit retry, branch notice).
- No transitional state had a maximum duration: a session the runner had lost stayed `resuming` for hours, and its
  task derived to `starting`.

## Decision

### 1. The platform starts its own failures again (`agent_hub.sessions.recovery`)
- **Causes** (`recovery.CAUSES`): `vm_start_failed`, `guest_unreachable`, `sandbox_failed`, `agent_start_failed`,
  `agent_exited`, `delivery_failed`, `device_offline`, `device_shutdown`, `hook_unavailable`, `vm_set_aside`,
  `stalled` (§2), `context_overflow` (added 2026-12-11, ADR-064 section 1a: the conversation no longer fit the model's
  context window even after compaction; the attempt starts a new conversation, `context_refused`) and
  `model_access_unavailable` or, for a pinned task of either agent program, `combination_unavailable` with the detail
  `credential` **when the owner holds a model credential that serves the task** (a lost or unreadable
  sign-in; without one the owner must connect one first and ADR-079's attempt applies).
  A credential serves the task when its sessions may run on it: the owner's own access, or a further subscription released to the task's organization (`agent_hub.sessions.model_kinds`, the release rule of ADR-788).
  An own API key the choice of the program leaves out beside a logged-out own subscription serves no ordinary task ([ADR-1027](1027-agent-programs-provider-families-and-access-kinds.md), amendment of pull request #4288, point 2).
  A further subscription released to nobody or only to another organization starts no attempt.
  A person's released one of the second program counts by the same rule while a device of the task's organization opens it ([ADR-1882](1882-review-2-prefers-the-accepted-second-program-model.md); `agent_hub.subscriptions.shared.Release.needs`).
  One the hub's verdict does not verify starts none either (`agent_hub.subscriptions.verdict`), nor one only the operator's pool releases when an operator restricted the task to a device that is no platform device.
  A verdict that holds for one kind of device alone counts only while the organization has a device of that kind.
  For a hosted orchestrator ([ADR-320](320-hosted-orchestrator.md)) that an organization of its owner serves, exactly the subscriptions of that organization count and never the owner's own access (`model_kinds.pooled`); on a device where none serves it, an own access of a program that device runs counts (`model_kinds.own_kinds`).
  They count when one device the task may run on opens them, not only the device it failed on: each device is judged alone, with its own organizations, features and platform state, for either program (`agent_hub.scheduler.reach.hosted_records`); a task an operator tied to one device counts that one alone.
  A login of an organization's own subscription continues the waiting hosted orchestrators of its members (`model_retry.after_org_credential`), and the task row names that organization (`serving_org_id`), so no client asks the owner for a login that continues nothing.
  A login of a person's further subscription continues the owner's waiting tasks it serves (`model_retry.after_own_record`), for both agent programs, whether the owner or the platform itself made it.
  A use that releases a subscription to someone it did not serve before continues them as well, a person's and an organization's; a new name, note or mailbox (`same_login`) continues none.
  A logout continues none, by kind or by ID: its client says `logout` ([ADR-1882](1882-review-2-prefers-the-accepted-second-program-model.md), "The login of the own sessions moves for both programs", point 6).
  The hub keeps the version that ended the login (`hub.credential.ended_version`), so a session that fails after the logout does not take it for a login either.
  Not: what a person or the
  organization decides or must change (`prompt_refused`, `runtime_exceeded`, `budget_exceeded`, `credit_exhausted`,
  `unassigned`, `model_quota_exhausted`), what has its own attempt (`capacity_exhausted`, `device_failed`, the
  interrupted session of ADR-087 §3.7) and `oom` (the session's own work).
- **When**: the failed session is the newest main session of an open task, no user
  stopped it and it was not `stopping`.
  Decided in the transaction that stores the failure, before it is stored, like
  the capacity attempt; the task never shows `failed` in between.
- **What it takes**: the undelivered prompts in order, and when the turn was running (`working`, not interrupted by a
  user; since the addendum of 2026-12-04 also a turn the platform cut off when no prompt reached the hub after the
  cut) the last accepted prompt again first – stored once as `redeliver_event_id` of the failed session; the attempt
  is then `failover_of` that session with the newest checkpoint pinned, so the runner hands that prompt over once more
  (ADR-087 §3.4) and does not wait for a final checkpoint of a session whose VM may be gone (ADR-087 §3.5; the restore
  note then speaks of a device failure or restart, which is what a lost VM is to the session).
  Nothing to take (no
  instruction is unanswered): no attempt - a session without an instruction would only wait.
  The attempt acts for the author of the first prompt it takes (`triggered_by`).
  Addendum 2026-12-04 (attempts that waited in `prompt_delivering` for an instruction that never came): an attempt
  after a session that itself continued an earlier one (`failover_of` set) and delivered nothing keeps that session's
  `failover_of` and `restore_object`, like the attempt after a capacity refusal - the device still holds the
  instruction as accepted by the earlier session, and it hands that row only to a session whose `failovers` entry names
  its holder (ADR-087 section 3.4).
  Before, the attempt got no `failover_of`, the row stayed with the earlier session
  and nothing in the runner's log said why.
- **Limit against loops**: `MAX_ATTEMPTS` = 3 automatic attempts in a row since the last session a person caused (a
  session whose first transition has no reason); the hub's other attempts in between neither count nor break the row.
  Attempt n waits `BACKOFF_SECONDS[n-1]` = 30 s, 120 s, 600 s (`not_before`); the task is meanwhile `scheduling` with
  the new reason **`recovering`** (category `interrupted`; attention `working/starting`: nobody must act yet).
  A
  person who writes meanwhile ends the wait (`recovery.hurry`); the prompt goes to the attempt.
  After the third the hub
  gives up: audit **`session.recovery_exhausted {cause, attempts}`**, the task stays `failed` with the reason – now it
  is stuck, with "Retry" as before.
- **Visible note**: the attempt's first transition `requested` has the reason **`platform_recovery`** (added to
  `prompts.RETRY_REASONS`); the session row names `recovery_of`, `recovery_cause` and `recovery_attempt` (migration
  `0059_session_recovery`); audit **`session.recovered {from_session, cause, attempt, attempts, not_before}`** by the
  hub; the task screen shows one line: "The platform started this session again by itself after the previous one
  failed (<reason>) – automatic attempt n".
- Both settings are constants (reasons `retry` and `time` of `fixed_limits.json`): they bound one action, no count of
  things a person creates.

### 2. Every transitional state has a maximum duration (`agent_hub.failover.watchdog`)
- Job `failover.watchdog` every 30 s in every hub process.
  Maximum durations (`MAX_SECONDS`, changed by the addendum of 2026-12-26): `requested` on a device
  10 min (measured from the placement, new column `session.placed_at`; a session still waiting for a device is
  `scheduling` with the scheduler's reason and is not watched), `vm_assigning` 10 min, `vm_ready` 10 min,
  `sandbox_ready` 10 min, `agent_starting` 15 min, `prompt_delivering` 20 min, `resuming` 20 min, `stopping` 10 min –
  well above a slow but working start (fourteen starts at once took 5 to 8 minutes on 2026-12-01, HOT-42), far below
  the hours a lost one stayed.
  (The owner's list says `starting`: that is the task state of the start chain and
  `resuming`; the watch is on the session states behind it.)
- Not watched: a session marked interrupted and a session whose device is not online – a device that
  is away is the device failure's (ADR-087), which moves or keeps its sessions.
- Not stalled: a main session in `prompt_delivering` without a prompt of the queue to deliver waits in its terminal for the person ([ADR-544](544-window-ssh-tmux-attach.md), `at_terminal`).
  Nor, since [ADR-1495](1495-monitor-self-heal-deadman.md) section 7 and only for the resume of a runner before that fix (a `resuming` without a reason), a `resuming` main session of an active monitor while a run of that monitor on that session was reported `ok` after the resume began and within the last 20 min, for at most 60 min after the resume began (`monitor_runs`).
  The guard never holds while a prompt routed to the session is still undelivered: a fixed runner resumes for such a prompt without a reason too.
  A named resume, one past 60 min, runs that stop reporting `ok` and a mode that is off are a real stall, which is ended and then started again by section 1.
- A start, resume or delivery beyond its maximum: the hub ends the session `failed` with the new reason **`stalled`**
  (actor the hub), sends its device the hint `reconcile` (the runner no longer finds the session in its desired state
  and stops it), and §1 starts the next attempt.
  A stop beyond its maximum: `stopped` with `stalled`, nothing started
  again (a person or a closing task asked for the stop).
- **A prompt that is never delivered** (addendum of the same evening: "Ein nicht zugestellter Prompt muss nach einer
  Höchstdauer von selbst zugestellt werden"; three prompts to a waiting or suspended session stayed undelivered for
  34 minutes, 30 minutes and hours – "PRD-Betrieb der Passkey-Wallet", "Sync-Dienst Schritte 1+2", "Architekturregel
  wallet-api" – and each time only `session stop` and the same prompt again helped): a main session `idle` or
  `suspended` whose oldest undelivered prompt and whose state are both older than `PROMPT_SECONDS` (5 min) is ended
  `failed`/`stalled` like above, and the automatic attempt of §1 takes the prompt **at once**, without its wait (a
  person waits for the answer).
  A session that holds its prompts on purpose – a model-quota wait (`wait_until`), a
  credit or budget stop – is left alone.
  A model-quota wait holds only while it holds (addendum of 2026-12-19): while `wait_until` is set or the session's
  current access order still waits (`hub.session_access.wait`; an order without an access keeps its wait in no
  `wait_until`), and, credit first, while its organization's credit is used up.
  The reason `model_quota_exhausted` alone holds nothing: it stays on a session that is still `suspended` after the
  hub lifted the wait (an urgency hold released, quota back), and read as a hold it kept the prompts of such sessions
  `waiting` for good (tasks #1718 and #2216).
- **No "working" without a running agent** (addendum of the same night, measured on the device: at 21:40 CET the
  session VM `vm-54eeaeb1` ran out of memory, six agents ended, their `agent-session-*` units were gone, the guest
  answered `Request timed out`, the hub listed all six as working, without `agent_exited`, `failed` or an alarm; the
  kernel's `oom_kill` counter stayed 0 and is no measure.
  The owner: "Eine Sitzung, deren Agenten-Prozess oder Dienst in
  der VM nicht mehr läuft, muss die Plattform innerhalb von Sekunden als beendet erkennen und selbst neu starten, in
  einer VM mit Reserve.
  „Arbeitet“ ohne Lebenszeichen darf es nicht geben."): the runner's daemon task
  `agent_liveness` (`agent_runner.startguard.liveness`, every 10 s) reads the active agent units of each VM that holds a
  `working`, `idle` or `prompt_delivering` session past the guest's control process (`VmManager.active_agents`:
  `limactl shell … systemctl list-units agent-session-*`).
  A session whose unit is missing at three reads in a row
  (about 30 s; a reload's restart or an idle session's suspend is over by then) ends `failed`/`agent_exited` under the
  deliverer's lock and a fresh read of its state, its guest session is stopped in the background, and §1 starts it
  again; the runner places that start only in a VM with room (`session_room`), so the full VM gets none.
  A VM that
  does not answer the read is not judged.
- **A guest's report is never discarded** (second incident, 2026-12-01 20:46–20:53 UTC: the guest's control process
  answered too slowly, the notice addon's decision hook failed 21 times, the guest ended six working sessions with
  `failed`/`hook_unavailable` and stopped their units – and the runner logged six `record_skipped kind=session.state
  error=ValueError`, so hub and runner kept them `working`; the owner's requirement, in short: the runner never
  discards a state report of the guest, an unreadable one makes the session failed, never working).
  The cause: the
  runner's own list of failure reasons (`agent_runner.sessions.records.FAILURE_REASONS`) lacked `hook_unavailable` (and `device_failed`,
  `stalled`), so `advance` refused the guest's report.
  The list now equals `contracts/enums/session-failure-reasons.json`
  (a test compares them), and a `session.state` report of a session on the VM that cannot be read or applied ends the
  session `failed`/`guest_unreachable` (fact line `runner.journal state_unreadable`) instead of being skipped; §1 starts
  it again.
- "Not counted as running": a task whose session hangs in a transitional state no longer stays `starting` – after the
  maximum it is `scheduling/recovering` and then either runs or, after the last attempt, is `failed` and counts as
  stuck.
  The overview groups themselves change in stage 2 (the situation "Steckt fest" here, the other situations in
  HOT-53), so they change once.

### 3. A continuation of the platform keeps the acting person
- The cause of the case of 2026-12-01: after the provider revoked the session's token ("OAuth token revoked", HOT-26),
  `model.fallback._renewed` handed the renewal sentence to the guest directly (`guest.register_prompt`), the only
  continuation of the runner that did not go through `acting.continuation`.
  Its `prompt_accepted` found no author, the
  turn's acting user became unknown, and every `github.*` operation of the turn was refused with
  `github_not_connected` (`acting.NO_ACTOR`).
- Now the renewal sentence is recorded first with the person of the interrupted turn (`acting.turn_actor`, cause
  `model`; only while that person still writes in the session's workgroup, `acting.still_acting`, else nobody), carries the platform's sender line and is audited `session.continued`; the continued turn acts for that
  person.
  A structural test keeps the class closed: a prompt reaches a guest only through `prompts.speaker.register`,
  and every module that hands over a prompt with a platform sender line records its person first.
- The other continuation paths keep the person already: a runner restart keeps `runner.session.turn_actor` in the
  runner's store; the hub's attempts (§1, ADR-049, ADR-087) deliver the person's own prompt events again, whose
  verified author becomes the acting user of the turn (`acting.prompt_accepted`).

### 4. Interfaces (additive, ADR-027 §3; contracts/changes/HOT-51.md)
- Session failure reason `stalled`; scheduling reason `recovering` (category `interrupted`); audit actions
  `session.recovered`, `session.recovery_exhausted`; `session_row` optional `recovery_of`, `recovery_cause`,
  `recovery_attempt`.
  The guest's bundled contracts name the failure reasons, so the guest version records the new
  digest (it never writes `stalled` itself).
  Roll-out: hub first (an older hub refuses nothing new from the runner).

## Consequences
- The 13 + 1 cases of 2026-12-01 would have continued by themselves: the `agent_start_failed` ones after 30 s with the
  instruction, the VM losses with the interrupted instruction, the 7.5-hour `resuming` after 20 minutes, the
  model-access failure with the stored credential, the passkey-wallet task without a second instruction.
- A platform fault that lasts longer than the three waits (about 13 minutes) still ends in a stuck task, now with one
  `session.recovery_exhausted` row that says so; stage 2 counts and alarms them.
- A start that is legitimately slower than its maximum (a heavily loaded device) is ended and started again: the
  maxima are generous and are lowered once HOT-42 has made starts fast.

## Addendum (2026-12-04): a turn the platform cut off counts as running

### Finding
After release 49 a device's runner found the workgroup VM of three working main sessions stopped (09:13 UTC).
As
05-runner.md section 6.3 prescribes it paused them (`working` -> `idle` -> `suspended`, reason `device_restart`).
They
failed only afterwards: two `agent_exited` (the guest reported the agents the stop had ended), one `sandbox_failed`
(its resume).
Section 1 took the interrupted instruction again only when the failed session was `working` at the
failure; these were `suspended` or `resuming`, nothing else was pending, so no attempt was made, and a person
restarted all three by hand.

### Decision
`recovery.planned` takes the last accepted prompt again also when the platform had cut the newest turn off:
the transition right after the session's newest `working` is `idle` with a reason of `recovery.CUT_REASONS`
(`device_restart`, `vm_lost`; `recovery.cut_by_platform`), and no prompt reached the hub for the session after that
cut: a later prompt replaces the cut instruction - a successful resume would have handed over only that one - so the
attempt takes only the later prompt.
Everything else of section 1 applies unchanged: the cause must be one of
`CAUSES`, a user's stop or interrupt of that turn wins, the attempts are counted and limited.
A turn that ended
normally (`idle` without a reason) or a later turn after the resume that ended is not repeated.

### Consequences
- The three sessions of the finding would have been started again after 30 s with their interrupted instruction.
- No contract change: the reasons are the runner's existing ones.

## Addendum (2026-12-11): a turn its device resumed again, and a row that a finished turn renews

The owner's rule of the 429 and overflow cases: a session must never need a person to recover.

### Finding
Task 01a260ae (session 01a26459): the session was `suspended`, a prompt resumed it (`resuming`, then `working` at
10:24:56 UTC); at 10:26:29 its device reported `resuming` again while the turn ran - `working` -> `resuming`, no
`idle` between - and that resume never ended.
The watchdog ended the session `failed`/`stalled` at 10:47:13 (20 minutes
of `resuming`, section 2).
Section 1 found nothing to take: the prompt had been delivered (nothing pending), the
session had not failed `working`, and no `idle` with a cut reason followed its newest `working`.
No attempt was made,
the task stayed `failed` with "Retry" until a person wrote at 10:47:38.
The task had two failed main sessions before;
they did not matter here (the session was caused by a person's prompt, so its failure would have been attempt 1), but
the same row would have run out after three faults of a long task even when each attempt had got on with the work.

### Decision
- A session that left `working` for `resuming` or `suspended` without an `idle` broke its turn off like the
  platform's cut of the addendum of 2026-12-04, and gets the same rule (`recovery.cut_by_platform`, `BROKEN_OFF`):
  `recovery.planned` takes the last accepted prompt again when it fails later (in `resuming` as in the finding, or
  `suspended`), unless a prompt reached the hub after that transition - a later prompt replaces the broken-off
  instruction ("forget that, do Y" is never undone).
  A session that fails `working` repeats its instruction as
  before; a resume after a turn that ended (a wake without a prompt) takes nothing, as before.
- The row of attempts ends with a session that finished a turn and went on with the next (`working` followed by an
  `idle` that is no cut and a later `working`, `recovery.TURN_DONE_SQL`), as it ends with a session a person caused:
  a fault after real progress starts again at attempt 1 with the short wait.
  A turn that ended only to fail (the
  failed turn of a conversation that no longer fits) is no progress, and three attempts without progress still make
  the task stuck.
- The attempt's session row names `recovery_not_before` while it waits unplaced; the web says when the task continues
  by itself ("continues the task by itself at ..."), and once that time has passed while no device took it yet, that
  it continues as soon as a device has room.
- The hub decides all of it ([KONZEPT E-71](../KONZEPT.md#e-71), a device decides nothing); the device reports
  transitions only.

### Consequences
- The session of the finding would have been started again 30 s after the watchdog ended it, with the prompt of
  10:24:48 delivered once more and the newest checkpoint pinned.
- Contract change: the optional `session_row.recovery_not_before` (contracts/changes/CONTEXT-OVERFLOW.md).
- Why the device resumed a working session is a device fault outside this addendum (the hub cannot see it); whatever
  its cause, the hub now recovers from it.

## Addendum (2026-12-11): the attempt after a failed start goes to another device

Rule [E-78](../KONZEPT.md#e-78) point 6: when work fails on a device, the hub gives it to another one.
Before, the
scheduler placed the attempt after `agent_start_failed` like any new session - with equal scores on the device with the
smallest ID, so mostly on the device it had just failed on.

### Decision
- The attempt of section 1 whose failed session ended with a start cause (`vm_start_failed`, `sandbox_failed`,
  `agent_start_failed`, `guest_unreachable`, `vm_set_aside`, `delivery_failed` in the start chain, and `stalled`, with which the watchdog of section 2
  ends a start that hung) before it ever worked avoids that session's device: it
  is left out of the devices the whole judgment found eligible while another of them remains, so avoiding never makes
  a strained or failing device eligible (`agent_hub.scheduler.health.avoided`, `core.choose(avoid=...)`, the log line
  ends with `avoided=<device>`); with no other eligible device it takes the same device again rather than waiting.
- A device with three or more sessions whose start failed (a start cause before they worked, or a work VM request
  that failed `upstream_error`, the runner's answer to a failed clone, boot or resume and to anything else that went
  wrong unexpectedly in the request - an executor exception, or a code outside the closed list that its pipeline
  replaces by `upstream_error` (each time: the device did not give the session its work VM) - not `workvm_unavailable`,
  its answer when it started nothing or kept a VM whose resume failed stopped because its volume was away or its
  instance could not be confirmed gone; each session once) in the last 30 minutes is no candidate for a new session or a
  target of ADR-631 while another eligible device has fewer than three (`03-api.md` §4.6.2 point 8); the hub's textfile reports the count per device and the
  alert `agent-hub-device-start-failing` names the device.
  It complements the runner's own
  `agent-runner-vm-start-failed`, which fires on any failed VM start of a device; the new count is what the scheduler
  excludes a device on.
- Nothing is stored: the counts come from the session and operation rows (partial indexes, migration
  `20261211210149_device_start_failures`), and a repaired device takes work again once its failures leave the window.

### Consequences
- An attempt after a start that failed on a disturbed device starts on another eligible device instead of waiting for
  the same device to recover.
- Still open ([KONZEPT part D](../KONZEPT.md#d-offen), row E-78): a work VM whose start failed is requested again on the session's own device,
  a child session whose start failed gets no attempt on another device (section 1 covers main sessions only), and a
  session that already worked and whose resume failed is neither avoided nor counted (its attempt is placed like a new
  session).
- The addendum of 2026-12-22 below closes this last point for a resume the watchdog ended.
- No contract change: the log line and the textfile are internal.

## Addendum (2026-12-22): a resume that does not come back after an ended turn

### Finding
- Task 01a29cae, session 01a29cae-045d on an online device: `idle` (its turn ended to wait for its subagent on another device), `suspended`, `resuming`, and 20 minutes later the watchdog's `failed/stalled`.
- The attempt found nothing to take - no undelivered prompt, and the turn had ended, so it was no cut - and the task stood `failed` until a person wrote; the subagent's end woke nobody.
- The runner leaves a resume that answered `retry` after its `resuming` transition in `resuming` (`agent_runner.prompts.resume`), and no caller retries it by itself.
- The prompt delivery retries it only for a prompt of the queue, a terminal wake only when a person opens the terminal, and the continuations of a credit or model pause only for a recorded pause.
- The runner's notice callers (pull request watch, moved target, auto-fix; the keeper until ADR-1316 P9a) resume only a `suspended` session and skip a `resuming` one.

### Decision
- When the watchdog ends a main session in `resuming` whose newest turn ended with an `idle` that is no cut while a subagent or an operation below it was at work (`recovery.open_below`), the attempt takes its last instruction again, as for a cut turn, unless a prompt reached the hub after the rest began (`recovery.repeats_open`).
- Such a session with nothing open only rests, like a session whose agent exited after its turn: the task is `idle`, not `failed` (`recovery.resume_stalled`, `taskstate.RESTING_FAILURES`).
- A session `suspended` after its turn for a reason other than the idle timer, `device_restart` or `vm_lost` (a credit, budget, model-quota or model-switch pause) does not rest: its device resumes it for a continuation it keeps on the device only, so the task stays `failed`, as ADR-076 says for a session suspended with `credit_exhausted`.
- The attempt after a resume the watchdog ended avoids that device while another one is eligible, also when the session had worked; it is no start failure and is not counted (`health.STALLED_RESUME`).

### Consequences
- A stalled resume of a resting session never leaves its task `failed` by itself, except after a credit, budget, model-quota or model-switch pause after its turn; the attempts stay bounded by `MAX_ATTEMPTS`.
- Still open: a resume failure the runner reports itself after an ended turn (`vm_start_failed`, `agent_start_failed`, `guest_unreachable`) is neither avoided nor rests, and the runner's resume has no deadline of its own.

## Addendum (2026-12-22, later): an agent that exits while its session rests with work below it

### Finding
- Task 01a29fc0: four main sessions failed `agent_exited` on 2026-12-22 (19:38:44, 20:37:54, 21:52:35, 22:15:27Z), each `idle` after its turn while its subagents worked.
- The runner stopped the subagents with their parent and deleted the task's work VM; the hub took nothing, because the turn had ended and no prompt was undelivered, and the task stood `failed` until a person wrote.
- The addendum of 2026-12-14 to ADR-076 (#1198) kept such a task `failed` on purpose, because nothing would wake it; the addendum above repeats the instruction only for a resume the watchdog ended.

### Decision
- A main session that fails `agent_exited` from `idle`, or from a `suspended` after its turn, while a subagent or an operation below it was at work when its rest began (`recovery.open_below`), is started again like a stalled resume: the attempt takes its last instruction again, once per failure (`recovery.repeats_open`), unless a prompt reached the hub after the rest began, which replaces it.
- A pause for a credit, budget, model quota or model switch after the turn keeps the task `failed`, as above; without work below it the session only rests, as before.

### Consequences
- The task shows `scheduling` with the reason `recovering`, the attempt names `recovery_cause` `agent_exited`, and the audit has `session.recovered`; the attempts stay bounded by `MAX_ATTEMPTS`.
- Still open: the attempt starts with the newest checkpoint, not in the work VM of the failed session, which the runner deleted with the failure when no other session of the task was active.

## Addendum (2026-12-26): a start that gets no VM goes on on another device

### Finding
- On 2026-12-26 sessions stood placed on a device for up to 20 minutes without a VM while other devices were free (intern#800).
- Such a session waited for `MAX_SECONDS` (1200 s in `requested` and in `vm_assigning`) before it was ended `stalled`.
- A subagent ended that way got no next attempt: its parent's request failed.
- A runner could still start what the hub had ended: it learned of the end only with its next device state.

### Decision
- A session 120 s in `requested` or 300 s in `vm_assigning` (`PLACE_SECONDS`) is ended `failed`/`stalled` as soon as another device has room for it, judged by the placement's own rule before any lock.
  Without one the start goes on, now for at most 600 s in both states (`MAX_SECONDS`); then its attempt follows as well.
- The attempt starts at once with the undelivered prompt, or without one like the session it replaces, and never ends the task (`recovery.planned` with `placing`).
  Once `MAX_ATTEMPTS` attempts in a row are used up, the next ones wait `AGENT_HUB_REFUSAL_HOLD_SECONDS` each, like a chain of refusals for capacity.
- A subagent that never worked gets its next attempt after `stalled` in every state of the start chain, by the rule of a refusal for capacity (`child_retry.planned`).
- Nothing runs twice: the short time holds only for a device that announced `start.confirmed`.
  Its runner opens the session in the new VM only after the hub took `vm_ready` (`agent_runner.sync.confirm`).
  The hub's lock on the session's row decides which comes first, the end or `vm_ready`.
  A session the hub ended ends on the runner before any program of it ran.
- The device of the failed start is left out while another one has room.

### Consequences
- A runner without the feature keeps its start for 600 s, because it may run what the hub ended.
- While the hub is unreachable, a start waits in `vm_ready` until its state is answered; a running session is not concerned.
- The refused `vm_ready` of an ended start is still logged by the hub as a rejected transition.

## Addendum (2026-12-30): a late report of a device ends no session

### Finding
- The reports of the devices (the transitions of their sessions, through the outbox of each device) reached the hub minutes late on every reporting device.
- The watchdog of section 2 counted the age of a state by the hub's clock from the last report it held, so sessions that had started and worked on their device looked stuck in `requested` or `vm_ready`.
- It ended them `failed`/`stalled`, one of them minutes after the hub had carried out an operation of that very session, and each end started one more session on the loaded devices.

### Decision
- **A session that works is not stalled** (`watchdog.worked_since`): an operation reaches the hub directly, not through the outbox.
  An operation the session requested since its state began moves the age of the start chain and of `resuming` to that operation, at the hub's own time at the latest; `stopping` and the waiting states are judged as before.
- **A state is judged only as far as the device's reports reach** (`watchdog.report_lag`, `judged_since`): the delay of a device is the hub's time less the device's time of the newest transition it reported for one of its open sessions.
  Up to 10 s a report is on time; the delay counts 30 min at most (`LAG_CAP_SECONDS`) and only from a report the hub received within the last 20 min (`LAG_FRESH_SECONDS`).
- The delay moves the age of `requested` and `vm_ready`, which the hub counts from a moment the device acts on at once, and of a state an operation moved; a state between two reports of the device is late at both ends alike and keeps its age.
- Both hold for the early placement on another device (`PLACE_SECONDS`) and for the maximum (`MAX_SECONDS`) alike.
- The delay moves the time a prompt may wait undelivered for a waiting main session too (`PROMPT_SECONDS`, `watchdog.lost_prompt`): the report of `working` that shows the delivery is a transition of the device.
  A `stopping` the hub begins itself is not corrected: it ends `stopped`, and nothing is started again after it.

### Consequences
- A start that really hangs on a device whose reports are late is placed again or ended later by the delay, 30 min at most; on a device that reports on time or not at all, nothing changes.
- The runner's mode driver records an operation for a task's main session at a change of a working mode; it moves the limit of a hung start once by its length.
- The evidence is read before the locks of the watchdog and compared under them; the newest operation is read again with the statement that locks the session row, so one registered until then counts.
  No statement was added under the audit lock.
- The guard of a `resuming` session of an older runner (ADR-1495 section 7) counts its bound from the real beginning of the resume: an operation moves the limit of the resume, never that bound.

## Addendum (2026-12-31): the heartbeat shows what the late reports do not

### Finding
- The delay of the addendum before is an estimate from the last report that arrived: it is too small while the delay grows, and delays of up to 38 minutes were measured, above its bound of 30 minutes.
- The watchdog waited for the global audit lock without a bound, once for each session it handled.

### Decision
- **The hub keeps the session states a device's heartbeat names** (`device_presence.reported_states`, migration `20261230235500_device_reported_states`).
  The heartbeat comes every 15 s and does not pass the outbox; the runner sent the list all along and the hub dropped it, so no runner and no contract changes.
  Only the watchdog reads it (`watchdog.judged`): every state the hub shows and acts on still comes from the transitions.
- A session the device names `working` is never ended by the watchdog, `stopping` excepted.
- A session it names in another state than the hub reads has moved on (`moved_on`); its limit runs out later (30 min here, 60 min since the second addendum below).
- A session it names in the very state the hub reads is in it and is judged as before.
- **The watchdog waits at most 80 ms for each lock** (`brief_audit_lock`, as `scheduler.reschedule`): the end and its attempt are audit rows and need the global lock, the waiting does not.
  When the audit lock stays held, the pass ends and the next one begins again after 30 s; a session whose further locks are held is passed over.

### Consequences
- A start that hangs in the state both sides name is ended as before.
- A device whose outbox never empties again keeps a session it names `working`, which works; any other one ends 30 min after its limit (60 min since the second addendum below).
- While the audit lock is busy without a pause, a stalled session is ended later than its limit; the log names it (`watchdog.held`).
- Of a heartbeat split into several frames the hub keeps the last frame's share; a session it does not name is judged by the addendum before alone (since the second addendum below only once no frame named it `working` for 45 s; since the third every frame counts).

### Alternatives
- **The age by the device's own time of the transition**: it needs a bound against a wrong clock, and a start that hangs and a report that is late still look the same.
- **No end at all on a device known to be late**: a start that hangs there would stay without a limit, and the hub knows the delay only from reports that arrive.
- **The transitions past the outbox**: their order behind the other items of the device is what the hub's bookkeeping relies on.

## Second addendum (2026-12-31): a turn that ended behind late reports, and a longer bound

### Finding
- A waiting session took a prompt, worked and waited again before one report of it arrived: the newest heartbeat names it waiting, as if it had never taken the prompt.
  Where the measured delay was none, because the last report was on time or older than 20 min, the session was ended after 5 min and its prompt carried out twice.
- A start the heartbeat named further on was ended 32 min after its placement when another device had room, below the delay of 38 min measured on 2026-12-30.
- The last frame of a heartbeat split into several names no session, and a new connection names none before its first heartbeat: a session at work looked as if the device said nothing of it.
- A heartbeat stored between the evidence and the locks changes neither the session's row nor its transitions, so the watchdog did not see it.
- A prompt that came to a session after a long wait at its terminal got no later limit, because that counted from the start of the wait.

### Decision
- **The hub keeps when a heartbeat last named each session `working`** (`device_presence.worked_at`, migration `20261231005000_device_worked_at`).
  When that is later than the prompt's arrival and than the end of the last turn the hub knows, a turn the hub holds no report of took the prompt (`Judged.prompt_behind`), and the limit runs out later.
  That end counts by the device's own time of its report, because the report may be late itself and arrive after the next turn; a clock that runs behind holds the limit back by the bound below at most.
  The first 10 s after that end prove nothing, since a heartbeat and the report of a turn's end may cross.
  The column holds the 2,000 sessions named last at most (`KEPT_SESSIONS`), because the device names them itself and the hub does not check them there.
- **What the heartbeat proves holds a limit back 60 min** (`HELD_SECONDS`), for this turn and for a session that moved on; it replaces the 30 min of the addendum before there.
  The measured delay keeps its bound of 30 min, because it rests on the device's own clock.
  A prompt that came to a session at its terminal gets the 60 min from its own arrival (`Judged.delivering`).
- **A session the newest frame does not name works while a frame named it `working` within 45 s** (`HEARD_SECONDS`, three heartbeats), and a device that connected within that time and sent no heartbeat yet is not judged (`Heard.works`; widened by the third addendum).
- **What the heartbeat says is read again in the statement that locks the session row**; when it says something else than the evidence, the next pass judges the session.
  No statement was added under the audit lock.

### Consequences
- A session that hangs is ended up to 45 s later after a reconnect of its device; a connection that sends no heartbeat counts as offline after 30 s.
- A prompt lost after such a turn, on a device whose reports are late, is given to a new session up to 60 min later than its limit.
- A start that hangs behind late reports, in a later state than the hub reads, ends up to 60 min later than its limit.
- A turn that began and ended between two heartbeats, under 15 s, is not seen; only the measured delay covers it.

## Third addendum (2026-12-31): every frame of a heartbeat counts

### Finding
- The runner splits a long heartbeat into several frames, the sessions before the VMs, and each frame replaced what the hub kept: after a last frame with VMs only, a start that had moved on looked as if its device said nothing of it.
  Behind reports 38 min late, and with room on another device, it was placed again and its prompt carried out twice.
- The first frame of a new connection ended the protection of every session, also of those only the second frame names.
- The 10 s in which a heartbeat and the report of a turn's end may cross counted from the prompt's arrival too, so a turn of a few seconds in a session that had waited for hours was not seen.

### Decision
- **`reported_states` keeps what each frame names for 45 s** (`NAMED_KEPT_SECONDS`, three heartbeats), as `[state, time]` by the hub's clock, until a later frame names the session again; it holds the 2,000 sessions named last at most, as `worked_at` does (`KEPT_SESSIONS`).
  The frames carry no mark that says which of them belong together, and a new one would need a new runner; the time needs neither a runner nor a contract nor a migration.
- **A session no frame of a connection named yet is not judged for the first 45 s of that connection** (`Heard.works`; narrowed by the fourth addendum); one a frame names is judged at once.
- **The 10 s count from the end of the last known turn alone** (`Judged.prompt_behind`): the prompt's arrival and the heartbeat's time are both the hub's own.
- A device's clock that runs ahead dates that end later than it was; it counts at the hub's time of its report at the latest, as before the second addendum.

### Consequences
- A session its device has no more is judged by what a frame last named of it for up to 45 s.
- A device that connects anew again and again within 45 s holds back the sessions it does not name for as long (ended by the fourth addendum).
- No release of the hub reads the form without the time: `main` got neither it nor the column before the time was added on `develop`.
  The release before them does not read the column at all, so it reads neither form differently.

## Fourth addendum (2026-12-31): a reconnect renews no protection

The fifth addendum below replaces the rules of a silence, of the 45 s and of what ends an unsteady contact; no release had them.
The keys `frame` and `before`, the bound of 60 min, the 5 min of a device that was away and the word from before a connection stay.

### Finding
- Every connect cleared `reported_states` and began 45 s in which a session no frame names was not judged.
  A device that connected every 30 s kept a session it had lost for good, although its complete heartbeats left the session out.
- Only a heartbeat dropped old entries from the row, so the watchdog still read one that was older than 45 s between two heartbeats.

### Decision
- **Only a heartbeat frame is a word of the device, a connect is none.**
  The hub stores a connect before any heartbeat arrives, also of a connection that ends without one, and `last_heartbeat_at` moves with it.
  So `reported_states` keeps the time of the newest frame itself (`presence.FRAME`), and a connect keeps every entry, moved to the key `before` (`presence.BEFORE`).
- **While a connected device sent no frame for 30 s, no session of it is judged**, only a stop as before (`presence.SILENT_SECONDS`, two heartbeats; `Heard.silent`).
- **After such a silence, a session no frame names is not judged for 45 s from the first frame** (`presence.BACK`), because that frame may name only a part of the sessions.
- **Both end once the device's contact was unsteady for 60 min** (`presence.UNSTEADY`, `HELD_SECONDS`), so neither connects without a frame nor frames after ever new silences hide a lost session for good while they come within 5 min of each other.
  That time begins with a connect or a frame after a silence, and frames that come for 45 s without a silence end it.
  A device without any contact for 5 min was away and not unsteady: its next connect begins the time anew (`presence.AWAY_SECONDS`, the default time of the failover).
- **While a device is silent, its last frame stays its word**, up to 60 min: a session it named within 45 s before that frame counts as named, so an unsteady device keeps the sessions it goes on naming.
- **A word from before the connection ends nothing** (`Heard.before`): the session is judged once the new connection names it or that word is too old.
- **The watchdog judges the age of an entry itself**, before the locks and with the locked row (`Heard.of`).

### Consequences
- A session its device has no more is judged 45 s after the last frame that named it, or after the first frame that followed a silence.
  On a device whose contact stays unsteady it is judged 60 min after that began, or, when a frame still named it within that time, up to 60 min after that frame.
- A device whose contacts are over 5 min apart and whose connections end within 45 s begins that time anew with each; its sessions are held back while it is connected.
- After these 60 min a session of such a device that its frames name only in part may be judged between two frames of one heartbeat.
- Once the connection ended, the rules for devices that are away count.
- While a release with the third addendum runs beside one with this addendum, neither ends a session for what the other wrote.
  The old watchdog does not read `before`, so it holds back a session no frame of the connection named for the first 45 s, as after a connect of its own.
  A row the old release wrote has no `unsteady`; the new watchdog holds such a session back for 45 s from the connect too (`watchdog._heard_sql`).
  A device that connects again and again through the old release therefore hides a lost session until the rollout ends.

## Fifth addendum (2026-12-31): only a complete heartbeat says that a device lost a session

### Finding
- Any frame counted as contact, also one that named a part of the sessions before its connection broke off.
  A session at work, named at 0 s, was ended at 46 s, after such a frame at 21 s and a reconnect at 45 s, before the new connection could name it.
- Protection hung on the time since a connect or a frame, so a pattern of connections could renew it.
  In cycles of 90 s with frames for 45 s, every pass of the watchdog fell into a protected time, each cycle began the 60 min anew, and a lost session stayed for good.

### Decision
- **A heartbeat is complete once the first frame of the next regular one came over the same connection** (`presence.BACK`).
  Only the first frame of a regular heartbeat carries the load measurement (03-api.md section 6.2), and a connection handles its frames in order.
  So that frame proves that every frame of the heartbeat before arrived, however far apart they came.
  Devices send a regular heartbeat every 15 s; an early one after a change of the VMs counts with the one before it.
  The proof needs two regular heartbeats with a measurement over one connection.
  An early heartbeat right after a connect does not count as the first of them, and a measurement that fails, as the first one after the start of a runner does, delays the proof by 15 s.
- **A session is judged as of the newest complete heartbeat** (`presence.WHOLE`, the time of its first frame), and a connect keeps that time.
  What a complete heartbeat said stays said, however the device connects; a frame that broke off, a connect and a silence say nothing.
- **What a frame named of a session holds until complete heartbeats left it out**: until the newest complete one is 30 s younger than that frame (`presence.NAMED_KEPT_SECONDS`, two heartbeats).
  In a steady contact that is 45 s after the frame, as before; no time alone ends it.
- **For a session no frame names, the limit runs out later by the age of the newest complete heartbeat** (`Heard.late`).
  A session of a device that sent no complete heartbeat yet is not judged.
- **Once no heartbeat was complete for 60 min** (`presence.UNSTEADY`, `HELD_SECONDS`), the newest frame counts instead, or the present when that frame is as old.
  That time counts from the last proof of a complete heartbeat, or from the first connect after 5 min without contact.

### Consequences
- A lost session of a device whose connections carry complete heartbeats is ended however often it connects; in steady contact at most about 30 s later than its limit.
- A device whose connections all end before a second regular heartbeat with a measurement hides a lost session up to 60 min; a session it goes on naming stays safe.
  After these 60 min a session its frames name only in part may be judged between two frames of one heartbeat.
- A device that is away over 5 min between such connections begins the 60 min anew with each; while it is away, the rules for devices that are away count.
- A device that cannot measure its load proves no heartbeat complete, so it hides a lost session up to 60 min as well.
  The placement gives it no new session either (ADR-819), except a child bound to its parent's device (`agent_hub.operations.placement`): in a test workgroup with one shared VM, or of a task with a dedicated Mac.
  Such a child whose start hangs there unnamed is held back up to 60 min.
- In a row a hub process of an older release wrote there is no `whole`: the watchdog then holds a session no frame names back for 45 s from the connect, as that release does.
- One more key in the JSON of `reported_states`; no migration, no change of the runner or of the contract.

### Alternatives
- **A new mark in the frames that says which belong together**: it needs a new runner on every device, and the load measurement already marks the first frame.
- **A time between two frames, such as 10 s, as the border of two heartbeats**: the frames of one heartbeat may come further apart, for example at a hub under load, and a session at work was judged between them.
- **Longer times**: a longer protection covers more broken heartbeats, and hides a lost session in more patterns of connections.

## Sixth addendum (2026-12-31): a device that cannot read its sessions says so

### Finding
- When the read of the sessions failed on a device, its heartbeat carried an empty list.
  The hub took it for a complete heartbeat that left every session out, so after 45 s of failed reads a session at work was judged like a lost one.

### Decision
- **`sessions` null in a heartbeat says that the device could not read its sessions** (03-api.md section 6.2, contracts/changes/HEARTBEAT-UNKNOWN.md).
  A complete heartbeat whose frames name no session says that it has none; an empty list in one frame of a split heartbeat says nothing by itself.
- **Such a heartbeat takes no session's word away.**
  It is contact, carries the load measurement and proves the regular heartbeat before it complete, but is never complete itself (`presence.BACK` stays null) and does not count as the newest frame.
  So after such heartbeats a proof needs again a regular one whose list is known, also an empty one, and the next regular one with a measurement, whose list may be null.
- The bound of the fifth addendum stays: once no heartbeat was complete for 60 min, a session no frame named for so long is judged by the hub's own times.

### Consequences
- A device whose store fails keeps its sessions at work and hides a lost one, both for at most 60 min.
- The hub goes out before the runners, because an older hub refuses the null and closes the connection.
  An older runner goes on sending the empty list until its next release.
- No migration and no new key in `reported_states`.

### Alternatives
- **No heartbeat when the read fails**: the hub would take the device for offline after 30 s and move its sessions.
- **The list of the last read that worked**: the hub would hear old states as new ones and could not tell the failure.
- **No bound for the unknown**: a device whose store stays broken would hide a lost session for good.

## Seventh addendum (2027-01-02): a subagent at rest is no stalled start

### Finding
- The steps of a start pass the backlog of a device's outbox, the first turn and its end do not ([ADR-048](048-outbox-push-pacing-start-to-start.md)).
  So the hub reads a subagent whose first turn is over as `prompt_delivering` until the outbox catches up, which took about two and a half hours on 2027-01-01.
- The heartbeat names it `idle`, which moved its limit by 60 min only: after 80 min the watchdog ended it or started it again, although its work was done.

### Decision
- **A subagent the hub reads in its start chain and its device names `idle` or `suspended` is not judged** (`agent_hub.failover.watchdog.rests`).
  The hub watches no subagent it reads in one of these two states, so this one is treated as it will be once its reports arrive.
- A subagent its device names in the state the hub reads, or in another state of the start, is judged as before.
- A main session keeps the limits of the addenda before: it may hold a prompt nobody delivered.

### Consequences
- A subagent whose reports never arrive stays in a state of its start at the hub while its device goes on naming it at rest.
- The parent still learns of the end of that turn with the outbox.

### Alternatives
- **A longer bound**: no bound is known that every backlog keeps.
- **The first `working` ahead of the outbox**: it would read as work after the turn is over (ADR-048).

## Eighth addendum (2027-01-02): an end kept for a running job is no stalled stop

### Finding
- An end the hub orders because a subagent's job is done ends no running job ([ADR-088](088-full-subagents-and-limits-as-settings.md), amendment PR-5819).
- The limit of ten minutes for `stopping` would end that stop as `stalled`, and the device would then stop the subagent and its job.

### Decision
- **Such an end is not judged while the device names the subagent in a state that does not end** (`agent_hub.failover.watchdog.end_kept`).
  The device is the one that sees the job, and its heartbeat is how the hub sees the hold; the wait has no bound, because the job has none.
- After the device's connection came back, the end is not judged before its first complete heartbeat either.
- Once the device names the subagent `stopping`, or a complete heartbeat leaves it out, the limit applies as before.
- Every other stop keeps its limit: a person's or the parent's stop, the end of the parent and the close of the task take the order back.

### Consequences
- The limit counts from the first `stopping`.
  A stop that meets an end kept for longer than ten minutes may therefore be recorded as `stalled` at once; the device carries it out the same way.
- A device whose program does not know the order stops at once and names `stopping`, so its stops are judged as before.

### Alternatives
- **A longer bound**: no bound is known that every job keeps.
- **A new report of the device**: the heartbeat already says it every 15 seconds.

## Alternatives
- **Restart inside the failed session** (a new start of the same session ID): a failed session is final (ADR-013) and
  the runner never starts a session ID twice; a new attempt keeps every guarantee of the existing attempts.
- **Leave the restart to the runner**: the runner does not know whether a person stopped the session, what the hub
  routed to it meanwhile, or how many attempts the task already had; and it is the runner that failed.
- **Unlimited attempts**: a fault that does not go away (a broken golden, a revoked account) would start sessions
  forever – the overload the owner named a bug.
- **A new task state "stuck"**: every client would need it; `failed` with the reason and the attention record already
  say it, and stage 2 makes the overview tell stuck from finished.
