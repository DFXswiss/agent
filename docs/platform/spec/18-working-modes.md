# 17 – Working modes

Design: [ADR-098](../adr/098-working-modes.md); rule [E-32](../KONZEPT.md#e-32); built by KOR-75 (step 1 of ADR-098
§9: the foundation, with no mode but a test mode).
Decisions of the build: [decisions/KOR-75.md](../decisions/KOR-75.md).

## 1. Catalogue

- `contracts/modes/INDEX.json` lists the modes in order, one data file each (`contracts/modes/<name>.json`), every
  entry valid against `contracts/modes/mode.json#/$defs/mode`: `name` (stable identifier), `version`, `title` and
  `summary` (de, en), `brief` (`Working mode: <name>`, the name of its rules in the line of section 5),
  `operations`, `drivers`, `settings` (a JSON schema; catalogue v1 admits only the empty closed object), `needs`
  (`modes`, `prerequisites` of [15-prerequisites.md](15-prerequisites.md)), `accesses` (D1–D9 of ADR-098 §7),
  `passes_on` (a session of a task with the mode may pass it on to the tasks it creates), `test`.
- Catalogue v1: `test`, then `auto_merge` (ADR-695, section 8), then `monitor` ([ADR-940](../adr/940-monitor-mode.md);
  `test: true` until its execution package P2), then `coordinator` ([ADR-1417](../adr/1417-coordinator-mode-the-pull-request-process-on-the-hub.md):
  the hub's job `coordinator.sweep` runs the pull-request process, no driver).
  The hub lists an entry with `test: true` only with
  `AGENT_HUB_MODES_TEST=1` (03-api.md §2); E2E and development set it, production does not.
- Hub and runner keep copies (`agent_hub.modes.catalog`); a test holds them equal to the contract.
  A new mode or a new
  version never switches anything on.
- `GET /v1/modes` lists each entry with `needs_all` (`contracts/modes/mode.json#/$defs/listed`): every mode it needs,
  directly or through another, each once in dependency order: each mode after the modes it needs, so switching them on
  in this order and then the entry meets every need (`catalog.needs_all`).
  Only the hub computes it (E-58): the task
  form and the task page of the web name the modes of `needs_all` that are not chosen and offer to choose them in one
  step (the task page switches them on one by one in that order, then the entry); `agent-platform modes list` prints
  `needs_all` after `needs:`.
  The data files never carry it.
- A task's handling (`todo`, `session`, `orchestrator`; ADR-1012, 03-api.md §4.15a) is no mode: the orchestrator
  session's no-own-code rule narrows a session, which only a rights profile does (ADR-098 §1), so it is the computed
  built-in profile `task_orchestrator`.
  Every mode can be switched on for such a task as for any other; the catalogue
  entry `orchestrator` of ADR-098 §1 stays free for its "plan, packages, helpers" driver.

## 2. Choosing and switching off

| Way | Who | Route | `way` |
|---|---|---|---|
| Web | a writer of the workgroup in the browser | `PUT /v1/tasks/{task}/modes/{mode}`, `modes` of `POST /v1/tasks` | `web` |
| Agent tool, MCP `set_task_mode` | the person's agent outside the platform, or the person's hosted orchestrator (ADR-1528) | the same routes | `tool` |
| Sentence | a session, with a quote of the verified instruction of its turn | operation `task.mode` → `PUT /v1/device/tasks/{task}/modes/{mode}` | `sentence` |
| Passing on | an agent paired inside a session of a task that has the mode (`passes_on`), for a task it created | the person routes | `inherited` |
| Hub | the hub itself, only `coordinator` (the workgroup's setting `hub_leads`, below) | none (`agent_hub.coordinator.enrol`) | `hub` |

- In a workgroup whose setting `hub_leads` is on, the hub switches `coordinator` on for the responsible task of every open pull request in a core repository, unless a person switched it off there ([ADR-1417](../adr/1417-coordinator-mode-the-pull-request-process-on-the-hub.md), addenda "The hub leads every pull request" and "Whether the hub leads is a setting of the workgroup").
  An admin of the organization switches the setting on the workgroup's settings page, with `agent-platform wg hub-leads --wg <wg_id> --on|--off` or with `PUT /v1/workgroups/{wg}/hub-leads` (03-api.md); without a row it is off.
  Switched off, the hub switches no further mode on there and switches the ones it switched on itself (way `hub`) off again (reason `hub_leads_off`, actor the hub, job `coordinator.withdraw`); a mode a person chose stays on.
  The main session of such a task is told with the notice of [ADR-1517](../adr/1517-no-open-pull-request-without-a-working-session.md) that it leads its pull request itself again, unless the hub leads it on for another open task in the mode (ADR-1417, addendum "The way back").
  When the mode comes on again after the hub ended it itself (`hub_leads_off`, `chooser_left`), the hub goes on from the kept driver state; after every other switch-off a mode starts afresh.
  It then drives every open pull request of the task by that pull request's own facts and in parallel ([ADR-3486](../adr/3486-every-pull-request-of-a-task-is-driven-in-parallel.md)).
- An agent whose pairing belongs to a session, other than the hosted orchestrator, gets `403 mode_needs_instruction`
  on the person routes for anything else.
  A mode whose `needs` are off is `409 mode_needs` with `detail.modes`; modes named together satisfy each other.
- Switching off: `DELETE /v1/tasks/{task}/modes/{mode}` (every writer and every agent of a writer, also a session's
  agent) or `task.mode {on: false}` (any session, no quote).
  One exception: no session switches `coordinator` off while the task has an open pull request, by neither way (`403 mode_stays_on`, `modes.routes.stays_on`; [ADR-1417](../adr/1417-coordinator-mode-the-pull-request-process-on-the-hub.md), addendum "A session leaves the mode on").
  Off takes effect at once: the device state no longer
  lists the mode, the driver stops at its next step boundary, the brief is gone from the session's next start or
  resume (as a session notice of a resumed conversation).
- **The chooser's rights count**: after every membership-log append (signal `log.appended`) the hub switches off each
  mode whose `chosen_by` lost `wg:write` on the task's workgroup (reason `chooser_left`, actor the hub).

## 3. The sentence (`task.mode`)

- Parameters `{mode, on, quote?}` (class `write`); `on: true` needs `quote` (3–1000 characters).
- The runner's pre-check (`agent_runner.modes.quote`): the newest prompt accepted into the requesting **main**
  session whose verified author is the operation's acting user (the person of the turn) is opened into memory, and
  the quote must be a part of it with white space collapsed and case folded.
  Otherwise `rejected`
  `mode_not_instructed` ("Only a person's instruction can switch on a mode: work on without it and say in your last
  answer that it stayed off."; ADR-2194: the session asks no question
  for it).
  A child
  session, a turn of several persons, an unreadable prompt and a turn of text typed into the session's window
  (`runner.session.turn_typed`, migration `20261210131326_session_turn_typed`, stamped on the operation at its receipt as
  `actor_typed`, which decides: typed text is stored nowhere, E-46, so there is no verified instruction to quote;
  ADR-636) never pass.
  Target of
  [ADR-538](../adr/538-a-runner-is-only-hardware.md) §4a (rule [E-62](../KONZEPT.md#e-62), last steps of P7): the
  party open decision D-538-3 names for verifying a prompt makes this check, and the runner gets only the outcome;
  until then it is the runner's pre-check.
- The executor reports the outcome with `PUT /v1/device/tasks/{task}/modes/{mode}` `{on, operation_id}`.
  The hub
  accepts it only for an `accepted`/`executing` `task.mode` of that task registered by the calling device; switching
  on needs the operation's `triggered_by` to hold `wg:write` (`403`), who becomes `chosen_by`.
  Refusals become the
  operation's error (`not_found`, `rights_denied`, `mode_needs`); `mode_stays_on` is `rights_denied` with the text "work on" (`agent_runner.modes.executors.STAYS_ON`).
  The quote never reaches the hub.

## 4. Record, audit, visibility

- `hub.task_mode` (migration 0057, 02-data-model.md): one row per task and mode ever chosen – `state`, `version`,
  `chosen_by`, `way`, `op_id`, `origin_task`, `changed_at`, `changed_by`, `reason`, `driver_state`, `settings_sealed`
  (always NULL in v1).
  Plaintext classification: 04-crypto.md §7 ("Working modes").
- Audit: `task.mode_on {mode, version, way, chosen_by, operation_id, origin_task}`, `task.mode_off {mode, reason,
  chosen_by, operation_id}`, `task.mode_driver {mode, step}` (a new driver step), `read.modes`.
  The hub's driver of `coordinator` writes `task.mode_driver` with `reason` once per new reason or code while it stays
  in `start`, with `read_failed` and `read_throttled` also the failed read (`read_code`, `read_status`, `read_at`,
  `read_remaining`, `read_reset_at`, as `pr.auto_merge`; ADR-1417 section 2).
  A hand-back writes its `reason` row in the step `handed_back`, after the row of its job (ADR-1417, "The hand-back").
  Its reason is one of auto-merge's reasons of a link without facts, or `not_named` (the hub cannot name the pull request).
  It names `job` and `head` on the row of every new job, also when the step stays the same, and writes one row with
  `reason` `undelivered` (with `job`, `head`) for a job that stays unconfirmed and one with `reason` `session_ended`
  each time it started a main session for a job (ADR-1417, addendum of 2026-12-21).
  The row of a job `fix_checks` or `write_back` also names its `cause`, a code without any name or text, so the figures tell a second job for another cause from a doubled one (ADR-1417, "The figures of named tasks").
  A job that stays unconfirmed is told to the device again after 15, 45 and 105 minutes and then every 120, without a
  further row; after one hour a resting session that did not take it ends `stopped` (`stalled`) and the task's next one
  starts (ADR-3370).
  A `hand_back` job that stays unconfirmed gets its `undelivered` row too (ADR-1417, "The hand-back").
  The row of the job `hand_back` names `head` only where the hub keeps its pull request's head (ADR-1417, "The hand-back").
  While it waits in a step without a job it writes `reason` once per new reason or code (`checks_pending`, `checks_held`,
  `light_missing`, `fork_head`, `auto_fix`, `conflict_list`, `rerun_pending`, `turn_open`, or in `checks` auto-merge's read
  reason with the failed read; ADR-1417, addendum "Every silent wait names its reason").
  A head that adds nothing to its base waits in `observe` with the reason `no_change_yet` (ADR-1417, addendum of
  2026-12-22).
  The reason `merge_unknown` names a wait without a review job while GitHub's merge state of the head is not current,
  for at most 15 minutes (ADR-1417, addendum of 2026-12-23).
  Only two heads wait so (ADR-1417, addendum "A review needs no fresh read"): one whose last answer was a conflict, for which the session then merges the base, and one without any answer, whose review the hub then orders.
  A finished pull request waits with `person_merge` when only a person can make it Ready or merge it, and with `earlier_open` while an earlier one of its line `Merge order` is open (ADR-3371).
  While the hub leads, a pull request waits with `heavy_queue` while another one of its task has the job for the rows of its heavy runs, and with `base_red` while every red check of its head is red at the tip of its base too (ADR-3486, amendment of 2026-12-31).
  A head waits with `base_red` at most six hours in all, however often that wait ends and begins again, and its Review 1 and a job somebody works on go on meanwhile.
  The head of a fork waits in `checks` with `fork_head` for at most 15 minutes while the hub leads, then with `person_merge`: only a person may start its light checks (ADR-1417, addendum "A branch in a fork gets no light checks from the hub").
  A finished pull request waits with `no_change_yet` when its head adds nothing to its base: the hub neither makes it Ready nor merges it.
  What a session can remove is a job `ask` at once, and `ready_pending` or `merge_pending` lasts at most one hour before that job comes, counted after the quiet time of a link where there is one.
  A merge request of the head that waits or runs holds that hour, and its end starts it again, both at most six hours; a link whose merge the hub stopped at the head is a job at once (`merge_stopped`).
  Of pull requests that name each other in a ring as earlier ones, the newest one the hub leads gets the job to correct its text (`merge_order_ring`); one that may never finish is passed over (ADR-3371 point 5).
  A finished draft that the hub does not make Ready itself because only a person merges it, or because requested changes stand whose jobs were given, gets the job `closing` once, whose session requests Ready (ADR-3371 point 7).
  While the facts of a finished head are only stale, it stays in `done` with their read reason, and that time does not count to the hour.
  The wait of a pull request for a person (`agent_hub.personwaits`) holds only Ready and the merge: every job before them comes as without it, and the finished head waits with `person_wait` (ADR-3398).
  While the hub leads, a hand-back ends once the hub can lead the pull request, and until then it is ordered again while nobody works on it (ADR-3398).
  The reasons `review_late` and `light_late` name a review job, or a start of the light checks, that has not come 15 minutes after nothing else was left to wait for; both are errors of the hub.
  From ten rounds of a pull request on the row `many_rounds` names their `count`, one row for each further round, and the next Review 1 waits with `rounds_pause`, from 15 minutes up to two hours; the row `job_again` names how often a job came again without a result, from the third time on (ADR-4718).
  A head pushed for the job for migrations counts such a round too, and that job waits with `rounds_pause` like the Review 1 it comes in place of.
  While the hub leads, `review_waits_device` names a review whose subagent has no device yet, `review_refused` one whose subagent a limit refused until its job comes again, and `session_asked` a stop a session has the job `ask` for (ADR-4700; `person_asked` stands only in rows before it).
  A job that waits for the end of the session's turn has one row `parked` and is not `undelivered` meanwhile.
  A session whose turn showed no sign of work for two hours is replaced for the job that waits, with the row `turn_hung`.
  What keeps the hub from replacing a session that does not take its job has one row each: `session_busy`, `session_paused`, `session_updating`, `session_offline` or `no_device`.
  `session_busy` also names the turn of a session that has not taken a job within 15 minutes.
  All of this holds only while the hub leads, by the setting as each pass reads it.
  A review subagent whose job is done is ended by the hub 15 minutes after the end of its turn, as every finished subagent is, whatever its profile and whoever leads (05-runner.md section 13, "End"), but not while its parent has a `subagent.instruct` that goes on or succeeded less than 15 minutes ago.
  The reason `step_failed` names a decision of the hub that failed three times in a row, with the class of the error in `error`; it is written once, and the first decision that works ends it (ADR-1417, addendum "One failing pull request stops no other").
  Such a wait, as every wait above, never hands a pull request back (ADR-1417, "The hand-back").
  The reason is that a pull request the machine drives is never a candidate of the hand-back (`store._DRIVEN`).
  A row of a pull request of the task besides its newest one also names that pull request's `number`, also its last
  row `closed` once it is merged or closed (ADR-1417, addendum "Every open pull request").
  A hand-back's rows and its delivery's row name `number` only where the hub can name the pull request (ADR-1417, "The hand-back").
- The task row carries `modes` (the modes that are on; absent without), so the task list, the situation view and
  `agent-platform task show` show them; the web shows chips with "Ausschalten" and a notice line in the task header.

## 5. Brief

- `images/harness/RULES.md` has the section "Working modes", which maps every mode of the catalogue to its topic of the reference (`05-runner.md` §8): `mode-coordinator`, `mode-monitor`, `merge` for `auto_merge` and `working-modes` for `test`; a test checks every entry.
  How a mode is chosen, quoted, refused and switched off says the topic `working-modes`.
- The runner adds to the context block of a session start the line "Working modes of this task: …" naming the
  sections (request amender `modes.brief`).
  A guest with the change `HARNESS-CORE` gets the names of the modes alone, and only in a main session.
  Without a mode nothing is added.

## 6. Drivers

- Device state section `task_modes {api: 1, tasks: {task_id: [{mode, version, chosen_by, way, changed_at, driver}]}}`
  for the tasks with live sessions on the device; the runner keeps it (`runner.task_mode`, migration 0053).
  Since the ADR-1417 addendum of 2026-12-21 each entry also carries `turns`, the turn rules of a mode whose next turn the hub gives (`agent_hub.coordinator.turns`): `answer_turn_end`, `quiet_operations` and `wake_on_stopped_child`, null for every mode but `coordinator` and absent from an older hub.
  It is null for `coordinator` too while the machine drives no open pull request with a change for the task, also when it drives one for another task (ADR-1417, "An early stop no job continues" and "The hub leads every pull request").
  The runner keeps them in `runner.task_mode.turns` (runner migration `20261221181125_task_mode_turns`) and carries out `quiet_operations` and `wake_on_stopped_child` in `pings.wake` and `pings.note`.
  `answer_turn_end` is the hub's decision since ADR-1316 P9b (`agent_hub.movedtarget.store`, a case of such a task is `final` `unanswered`); the runner answers no turn end itself.
- `agent_runner.modes.drivers`: a driver per mode (`DRIVERS`); `run_once` (reconcile step `mode_drivers`) works each
  due mode once: state in `runner.mode_driver` (take-over from the hub's last reported state on a new device), rate
  budget per GitHub identity (`runner.mode_rate`, 600 per hour for all drivers of the device), the step, its
  operations recorded as operations of the task's main session through the ordinary pipeline (checks, registration,
  audit, execution) with the chooser as acting user for the audit only - they act with the task's access (ADR-636) -,
  the wake-up (a paused session is resumed and gets a content-free platform sentence naming the operation, the
  continuation path of ADR-081) and the report `PUT
  /v1/device/tasks/{task}/modes/{mode}/driver` (metadata only; `{on: false}` stops the driver).
  A driver steps only
  while the device's verified log still gives the chooser `wg:write` on the session's workgroup
  (`credentials.acting.still_acting`); otherwise the driver holds the mode - no step, no operation, no wake, its state
  unchanged - until the hub's switch-off (`chooser_left`, section 2) reaches the device.
- Drivers run no repository code and start no process (a structural test); repository code runs only as `test.run` in
  a fresh VM.
- The test driver requests `github.list_identities` once and wakes the session with it.
- A mode without a driver (`drivers: []`, as `auto_merge`) is never worked by `run_once`: what it changes is decided
  elsewhere (section 8).
  The hub takes no driver report for it (`404 not_found`) and sends its `driver` in `task_modes` as null: a state the
  hub keeps for such a mode (the coordinator's, ADR-1417) stays at the hub.
  For the coordinator the hub sends the mode's turn rules in `turns` instead: no turn end is answered (the hub's moved-target decision, `agent_hub.movedtarget.store`, since ADR-1316 P9b), and the end of `browser.close`, `mac.release`, `subagent.stop`, `workvm.release` or of a child the session stopped itself wakes no session.
  While the machine drives no open pull request with a change for the task, `turns` is null: the hub answers its turn ends (`agent_hub.movedtarget.store` reads the same condition) and every such end wakes the session, as without the mode (ADR-1417, "The hand-back" and "An early stop no job continues").
  The hub's continuation of an early stop (ADR-2194, `agent_hub.earlystop.store`, the switch `work_through`) reads the same condition.
  While the machine drives such a pull request, an early stop is `final` `unanswered` only when a job was handed to the session after the reported turn ended, whose own turn is about to begin, or when no person ever instructed the session.
  Every other one is decided like that of any other task, also after an earlier job of the mode, and the machine orders its next job after it.

## 8. The mode `auto_merge`

[ADR-695](../adr/695-auto-merge-per-task-and-pull-request.md) §10 (contracts/changes/ADR-695.md).

- Entry `contracts/modes/auto_merge.json`: version 1, `drivers: []` and `operations: []` - the **hub** decides on the
  watch of linked pull requests (ADR-608, [ADR-820](../adr/820-a-device-decides-nothing.md)), no driver of the runner
  -, empty settings, no needs, `passes_on: false` (a subtask does not inherit the merge of its parent's pull requests),
  `test: false` (offered everywhere), brief "Working mode: auto_merge".
  Chosen and switched off like every mode
  (section 2); the mode itself is never on by default, but since the owner decision of 2026-12-14 (ADR-695 "merge by
  default") the hub merges without it.
  Since the owner's rule of 2026-12-15 ([ADR-1276](../adr/1276-auto-merge-only-for-changes-that-alter-nothing-in-production.md))
  the hub merges only a head in a class that changes nothing in production, with the mode on or off; since ADR-1316
  P5 the hub reads the class of every link itself (ADR-1276, addendum of 2026-12-16), and a head in no class waits
  `not_eligible` (`no_class`, or why a declared class does not hold) and a person merges it.
  The classes are tests only, a bug fix with its test and a feature behind a switch that stays off on staging and
  production (ADR-1276, correction of 2026-12-16).
- Every pull-request link whose own setting is `inherit` (the default) wants auto-merge, with or without the mode; a
  link set `on` wants it as well, a link set `off` never - `off` is the opt-out, and the link wins.
  An `off` holds for the pull request (ADR-695 §1, amendment of 2026-12-22): while any link of the same core pull
  request that is not `merged` is `off`, no link of it wants auto-merge, whatever its own setting or the mode.
  A link is a **candidate** only when
  the workgroup's switch is on with a merge account, the task is open, the pull request has no outcome, and the hub has
  not ended auto-merge of the link (`merged`, `stopped`): 03-api.md §4.5 (`GET`/`PUT /v1/workgroups/{wg}/auto-merge`),
  §4.6 (`PUT …/pr-links/{epoch}/{tag}/auto-merge`), §6.1 (`auto_merge` of `GET`/`POST /v1/device/pr-watch`).
- The hub checks the conditions of ADR-695 §3 on the facts the watching device reports, in the order of
  `enums/auto-merge-reasons.json` (`agent_hub.automerge.conditions`, fail closed), keeps the first missing one as the
  link's reason (`hub.auto_merge_state`, 02-data-model.md §2.4) and, when none is missing, orders a merge (`attempt`)
  that the device carries out at exactly the head and facts the hub decided on.
  Three refusals of one head stop it
  (`stopped`) until a person sets the link again or a new head comes.

## 9. Open

- Mode settings (sealed under the workgroup key) – with the first mode that has settings.
- A guest feature flag for `task.mode` on older goldens (they refuse the unknown type locally).
- Sealed driver events beside the metadata state – with the first driver that needs content.
- D7 and D9 of ADR-098 §7 stay open decisions of the owner; nothing of this package depends on them.
