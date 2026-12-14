# 17 – Working modes

Design: [ADR-098](../adr/098-working-modes.md); rule [E-32](../KONZEPT.md#e-32); built by KOR-75 (step 1 of ADR-098
§9: the foundation, with no mode but a test mode).
Decisions of the build: [decisions/KOR-75.md](../decisions/KOR-75.md).

## 1. Catalogue

- `contracts/modes/INDEX.json` lists the modes in order, one data file each (`contracts/modes/<name>.json`), every
  entry valid against `contracts/modes/mode.json#/$defs/mode`: `name` (stable identifier), `version`, `title` and
  `summary` (de, en), `brief` (the heading `Working mode: <name>` of its section in `images/harness/RULES.md`),
  `operations`, `drivers`, `settings` (a JSON schema; catalogue v1 admits only the empty closed object), `needs`
  (`modes`, `prerequisites` of [15-prerequisites.md](15-prerequisites.md)), `accesses` (D1–D9 of ADR-098 §7),
  `passes_on` (a session of a task with the mode may pass it on to the tasks it creates), `test`.
- Catalogue v1: `test`, then `auto_merge` (ADR-695, section 8), then `monitor` ([ADR-940](../adr/940-monitor-mode.md);
  `test: true` until its execution package P2), then `coordinator` (ADR-840, section 7; `test: false`, listed
  by every hub).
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
| Agent tool, MCP `set_task_mode` | the person's agent outside the platform | the same routes | `tool` |
| Sentence | a session, with a quote of the verified instruction of its turn | operation `task.mode` → `PUT /v1/device/tasks/{task}/modes/{mode}` | `sentence` |
| Passing on | an agent paired inside a session of a task that has the mode (`passes_on`), for a task it created | the person routes | `inherited` |

- An agent whose pairing belongs to a session gets `403 mode_needs_instruction` on the person routes for anything
  else.
  A mode whose `needs` are off is `409 mode_needs` with `detail.modes`; modes named together satisfy each other.
- Switching off: `DELETE /v1/tasks/{task}/modes/{mode}` (every writer and every agent of a writer, also a session's
  agent) or `task.mode {on: false}` (any session, no quote).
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
  `mode_not_instructed` ("Only a person's instruction can switch on a mode; ask with human.question.").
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
  operation's error (`not_found`, `rights_denied`, `mode_needs`).
  The quote never reaches the hub.

## 4. Record, audit, visibility

- `hub.task_mode` (migration 0057, 02-data-model.md): one row per task and mode ever chosen – `state`, `version`,
  `chosen_by`, `way`, `op_id`, `origin_task`, `changed_at`, `changed_by`, `reason`, `driver_state`, `settings_sealed`
  (always NULL in v1).
  Plaintext classification: 04-crypto.md §7 ("Working modes").
- Audit: `task.mode_on {mode, version, way, chosen_by, operation_id, origin_task}`, `task.mode_off {mode, reason,
  chosen_by, operation_id}`, `task.mode_driver {mode, step}` (a new driver step), `read.modes`.
- The task row carries `modes` (the modes that are on; absent without), so the task list, the situation view and
  `agent-platform task show` show them; the web shows chips with "Ausschalten" and a notice line in the task header.

## 5. Brief

- `images/harness/RULES.md` has the section "Working modes" (how a mode is chosen, quoted, refused and switched off)
  and one section per catalogue entry ("Working mode: test", "Working mode: auto_merge"); a test checks every entry
  has its section.
- The runner adds to the context block of a session start the line "Working modes of this task: …" naming the
  sections (request amender `modes.brief`).
  Without a mode nothing is added.

## 6. Drivers

- Device state section `task_modes {api: 1, tasks: {task_id: [{mode, version, chosen_by, way, changed_at, driver}]}}`
  for the tasks with live sessions on the device; the runner keeps it (`runner.task_mode`, migration 0053).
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
- What a step sees (`agent_runner.modes.steps.Current`, ADR-840 section 2): the driver's state, the time of the pass,
  `turn_ended` (the task's main session is `idle` or `suspended`), the task's operations of the types the driver
  `watches` (at most 100 per type, newest first, from `runner.operation`) and, for a driver with `pulls`, the task's
  pull requests (`results.task_pulls`: this device's, and when it knows none the hub's registration of another
  device; read before the step's transaction, only when the step is due). A step that changes nothing but names a
  delay keeps the time of its next step without a report.
- Drivers run no repository code and start no process (a structural test); repository code runs only as `test.run` in
  a fresh VM.
- The test driver requests `github.list_identities` once and wakes the session with it.
- A mode without a driver (`drivers: []`, as `auto_merge`) is never worked by `run_once`: what it changes is decided
  elsewhere (section 8).

## 7. The mode `coordinator`

Design: ADR-840 (https://github.com/DFXswiss/agent/pull/840). The driver `agent_runner.modes.coordinator` sequences
the task's pull request (the one with the highest number) with operations of the task's main session and the chooser
as acting user:

- Steps `start`, `observe`, `review_1`, `review_2`, `checks`, `done`, `fixing`, `conflict`, `asked`, `closed`;
  counters `epoch`, `since`, `rounds`, `retries` (ADR-840 section 3). Constants: a read every 180 s (every hour in
  `done`, `asked` and `closed`), a review run waits 4 h for its verdict and is started once more, a wake waits 2 h for a
  push, checks 6 h, at most 10 rounds of findings and red checks.
- It decides on the newest `github.get_pull_request` `brief` requested after the task's last `github.push` or
  `github.rebase` finished (its `checks.state` is the state of the head's checks), and acts on the session's work only
  once the turn has ended; review runs are followed whatever the session does. It requests no read while one is on its
  way, and asks the person after 5 failed reads in a row.
- A review run is a `subagent.request` without a profile, purpose `coordinator run <n> <repo>#<number> <first 12
  digits of the head>`, with a fixed prompt: review against `CONTRIBUTING.md` and `REVIEW.md` at the base revision,
  change nothing, post the A38 review comment of run 1 or 2 and give `review.verdict` for exactly that head. Its
  verdict is the child's on that head in the newest `github.list_reviews`; its child is stopped with `subagent.stop`
  when the run is over.
- Wakes: a fresh `github.list_reviews` (a rejected run), a fresh `github.get_pull_request` (checks failed or green),
  `github.merge_base` (GitHub reports a conflict). `human.question` with a fixed text names the pull request and the
  reason when the round limit is reached or nothing moves.
- Brief: "Working mode: coordinator" of `images/harness/RULES.md`.

## 8. The mode `auto_merge`

[ADR-695](../adr/695-auto-merge-per-task-and-pull-request.md) §10 (contracts/changes/ADR-695.md).

- Entry `contracts/modes/auto_merge.json`: version 1, `drivers: []` and `operations: []` - the **hub** decides on the
  watch of linked pull requests (ADR-608, [ADR-820](../adr/820-a-device-decides-nothing.md)), no driver of the runner
  -, empty settings, no needs, `passes_on: false` (a subtask does not inherit the merge of its parent's pull requests),
  `test: false` (offered everywhere), brief "Working mode: auto_merge".
  Chosen and switched off like every mode
  (section 2); never on by default.
- While it is on, every pull-request link of the task whose own setting is `inherit` (the default) wants auto-merge; a
  link set `on` wants it without the mode, a link set `off` never (the link wins).
  A link is a **candidate** only when
  the workgroup's switch is on with a merge account, the task is open, the pull request has no outcome, and the hub has
  not ended auto-merge of the link (`merged`, `stopped`): 03-api.md §4.5 (`GET`/`PUT /v1/workgroups/{wg}/auto-merge`),
  §4.6 (`PUT …/pr-links/{epoch}/{tag}/auto-merge`), §6.1 (`auto_merge` of `GET`/`POST /v1/device/pr-watch`).
- The hub checks the conditions of ADR-695 §3 on the facts the watching device reports, in the order of
  `enums/auto-merge-reasons.json` (`agent_hub.automerge.conditions`, fail closed), keeps the first missing one as the
  link's reason (`hub.auto_merge_state`, 02-data-model.md §2.4) and, when none is missing, orders a merge (`attempt`)
  that the device carries out at exactly the head and facts the hub decided on.
  Three refusals of one head stop it
  (`stopped`) until a person sets the link again.

## 9. Open

- Mode settings (sealed under the workgroup key) – with the first mode that has settings.
- A guest feature flag for `task.mode` on older goldens (they refuse the unknown type locally).
- Sealed driver events beside the metadata state – with the first driver that needs content.
- D7 and D9 of ADR-098 §7 stay open decisions of the owner; nothing of this package depends on them.
- The rest of the mode `coordinator` (ADR-840, section "Open"): pickup of issues, mentions and orders, preconditions,
  the duplicate check across tasks, the assessment before the round limit, conflict mandates, leaving draft without a
  guard.
