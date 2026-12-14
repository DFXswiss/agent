# ADR-076: The situation view – every task in one attention category the hub derives from metadata

Status: Accepted (2026-11-24)
Superseded in part by [ADR-538](538-a-runner-is-only-hardware.md) (2026-12-03, rule E-62): §3 - with the last steps of P7 the text of `human.question` and `human.approval` is sealed by the guest under the session key and written by the party open decision D-538-3 names for the session's events, which also checks its length; the runner sees only the type and the IDs (§4a).
Until then this decision holds as written.
Changed 2026-12-02 by [ADR-484](484-cloud-task-window.md): the local session of E-47 is removed, and with it the attention rule for a local main session (rule 4).
Changed 2026-12-04 (HOME-TOTALS, rule E-58 of the owner: a business figure is computed once, by the hub): the summary carries `open_total`, and `GET /v1/me/attention/summary` gives the counters of every org of the caller with their sums; clients show them and add nothing up (section 4).
Amended 2026-12-14 by [ADR-1189](1189-start-page-net-free.md): while the feature `start_net_free` is on, the start page `/o/:org` shows net free of DFX Workspace instead of the situation view; the situations are reached from "Tasks" and their sub-pages, and the badge of `needs_decision_mine` stands on "Tasks".

- [KONZEPT](../KONZEPT.md): [§6](../KONZEPT.md#k-6), [§12](../KONZEPT.md#k-12), [Idee 31](../KONZEPT.md#k-idee-31), [Idee 32](../KONZEPT.md#k-idee-32)
- Deviates from DESIGN.md: no
- Summary: The situation view: every task has one attention record (needs decision, stuck, running, finished) that the hub derives from metadata it already holds; agents ask with `human.question` / `human.approval`; one notification per occasion

## Context
- The concept makes autonomous work the main purpose: "Das Dashboard priorisiert Agentenstatus, Fortschritt,
  Blockaden und erforderliche Entscheidungen" ([Idee 32](../KONZEPT.md#k-idee-32)); people, main agents and subagents
  are told apart and the dashboard shows responsibilities and relations ([Idee 31](../KONZEPT.md#k-idee-31)).
  The home
  of an organization was a prompt field with the recent tasks of one workgroup; the task overview (KOR-32,
  [E-21](../KONZEPT.md#e-21)) shows only task states.
  Nobody could see at a glance where a human is needed.
- Rules that bound the solution: there can be ten agents or a thousand ([E-02](../KONZEPT.md#e-02)); everything works
  without a browser ([E-04](../KONZEPT.md#e-04)); a missing precondition is started, not explained
  ([E-05](../KONZEPT.md#e-05)); no view may fail on the amount of data ([E-19](../KONZEPT.md#e-19)); the hub never sees
  content ([§5 Punkt 2](../KONZEPT.md#k-5-b2), ADR-003).
- The hub already holds, in plaintext and for other reasons (`04-crypto.md` §7): task state and reason, session
  states, reasons and the session tree, operation types, states and error codes, the event headers (kind, task,
  receive time) and the device assignments of the workgroups.
  Everything the situation view needs to sort a task is a
  function of these – except the agent's own statement that it waits for a person, and the question itself.

## Decision

### 1. One attention record per task, derived by the hub
- Table `hub.task_attention` (one row per task, migration `0021_task_attention`): `category`, `reason`, `ref_kind` +
  `ref_id` (the object the next action refers to), `since` (when the task entered this category), `seq` (counts the
  occasions: +1 whenever the category changes, or the reason or ref inside `needs_decision` / `blocked`; a phase change
  inside `working` changes neither `seq` nor `since`, so the lists do not reshuffle), `subagents_total`,
  `subagents_active` and `updated_at`.
  It is a projection: a pure function `derive` of the metadata in §2 computes
  it, nothing else writes it, and a lost row is rebuilt.
- Categories and reasons are closed lists in the contracts (`contracts/enums/attention.json`), extensible by adding a
  row (a later package adds its reason code and its mapping rule; clients show an unknown reason with its category's
  generic text).

- Category: `needs_decision`
  - Group in the view: "Needs your decision" (longest waiting first)
  - Reasons (plain words in the view): `question` "The agent has a question", `approval` "The agent asks for your approval", `connection_missing` "GitHub is not connected", `credit_empty` "The balance is used up", `device_missing` "No computer is assigned to this workgroup"
- Category: `blocked`
  - Group in the view: "Stuck" (newest first)
  - Reasons (plain words in the view): `session_failed` "The agent stopped with an error", `guest_error` "The agent's computer had a problem", `device_unreachable` "The computer is not reachable", `model_access_missing` "No access to an AI model", `no_capacity` "All computers are busy", `operation_refused` "An action was refused", `limit_reached` "A limit of the platform was reached" (ADR-088),
    `vm_set_aside` "The workgroup's computer would not start again – the operator was alerted" (HOT-34), `conflict_untold` "A merge conflict of its pull request could not be told to the agent" (ADR-608 amendment of 2026-12-12: an idle task with a link in a stored conflict that no session was told of past the bound - a link nobody read claims no conflict -, before `needs_decision/merge` of rule 6;
    ref: the main session)
- Category: `working`
  - Group in the view: "Running" (newest first)
  - Reasons (plain words in the view): the phase: `queued` "Waiting for a computer", `starting` "Starting", `working` "Working", `operation` "Running an action", `subagents` "Helpers are working"
- Category: `done`
  - Group in the view: "Recently finished" (newest first)
  - Reasons (plain words in the view): `idle` "Finished – waiting for you to close or continue", `closed` "Closed"

Note (2026-12-02): the words a card shows for its state are those of 06-web.md section 4.0 "One state per card"
("Result ready – waiting for you" for `idle`, …); the words of this table remain the reasons' plain words beside them.

### 2. Derivation (deterministic, first rule that applies)
Amended by [ADR-1148](1148-pause-tasks-by-urgency-when-free-subscription-quota-is-low.md) (2026-12-14): a task whose main session the urgency rule holds is `blocked/urgency_hold` (state word and situation `paused`, next action `urgency`, no `wait_until`), and `needs_decision/credit_empty` while its organization's credit is used up.
An open question of the task (rule 3a) comes before `blocked/urgency_hold`, and `needs_decision/credit_empty` before the question (section 10).

Inputs: the task row, its main session (newest of depth 0) with the end of its previous turn (its last `idle` before
its newest `working`; the guest may request an operation a moment before it reports `working`, so the start of the
turn is no reliable bound), the time of the task's newest `prompt` event (the last human input), the operations of
the task, whether its workgroup has an active assigned device, and its sessions.
"Last turn" = operations of the main
session created after the end of its previous turn and decided after the last human input.
Changed by the addendum of 2026-12-14 (section 10): rule 3a reads the questions of every main session of the task, not only of the newest one.
For rule 3a the last input of a person is the newer of the task's newest `prompt` event and the newest turn a person typed into the pane of one of its main sessions (a `working` transition with the reason `typed_prompt`).
A turn the platform starts itself (`platform_prompt`) is no input of a person.

1. Task `closed` → `done/closed`.
2. Task `failed` → by the main session's reason: `budget_exceeded`, `credit_exhausted` (KOR-31) → `needs_decision/credit_empty`; `unassigned` →
   `needs_decision/device_missing`; `model_access_unavailable` → `blocked/model_access_missing`; `device_offline`,
   `device_shutdown` → `blocked/device_unreachable`; `vm_start_failed`, `guest_unreachable`, `sandbox_failed` →
   `blocked/guest_error`; `capacity_exhausted` → `blocked/no_capacity`; `vm_set_aside` → `blocked/vm_set_aside` (HOT-34: the
   workgroup's VM would not start again and was set aside, the operator is alerted; "Try again" makes the replacement
   again); every other reason → `blocked/session_failed`
   (ref: the session).
3. Changed by the addendum of 2026-12-14 (section 10): a. comes first and is no longer bound to the last turn.
   a. The task has an open question: a `human.question` / `human.approval` of one of its main sessions that `succeeded` after the last input of a person and was not asked in the turn the main session works in now → `needs_decision/question` / `needs_decision/approval`
      (ref: the operation);
   b. the main session is not `working` (it ended its turn; the task may still be `working` because subagents run) and
   the newest operation of its last turn that matters is an operation that ended `rejected`, `denied`, `failed` or `expired` with a blocking error code, and no later
      operation of the same type of the task `succeeded`: `github_not_connected` → `needs_decision/connection_missing`;
      `budget_exceeded`, `credit_exhausted` → `needs_decision/credit_empty`; `rights_denied`, `repo_not_accessible`, `repo_not_allowed`,
      `branch_protected`, `secret_detected`, `model_not_allowed` → `blocked/operation_refused`, `limit_exceeded` → `blocked/limit_reached` (ADR-088) (ref:
      the operation).
      Other error codes (`params_invalid`, `no_changes`, `non_fast_forward`, `timeout`, …) are the
      agent's own business and do not matter.
   An open question of a. comes before the record of every other rule except rule 1 and the `needs_decision` reasons `credit_empty`, `device_missing` and `quota_choice` of any rule (section 10).
   An agent that carries on after asking (a subagent's finish wakes it) keeps its question open until a person answers it (addendum of 2026-12-14, section 10).
4. Task `scheduling` → by its waiting reason (03-api.md §4.6.2, KOR-41): `no_device`, `platform_access_required` →
   `needs_decision/device_missing`; `device_offline`, `placement_offline` → `blocked/device_unreachable`;
   `credit_exhausted` → `needs_decision/credit_empty`; `capacity_exhausted`, `wg_vm_limit`, `placement_full`,
   `keys_pending` (a key of an organization device is still on its way) → `working/queued`; without a known reason:
   no active device assigned to the workgroup → `needs_decision/device_missing`, otherwise `working/queued`.
   (The
   rule for a local main session of ADR-308, `working/starting` before all of these, is gone with the local session,
   [ADR-484](484-cloud-task-window.md).)
5. Task `starting` → `working/starting`.
   Task `working` → an operation of the task `accepted` or `executing` →
   `working/operation`; no session of depth 0 `working` but a subagent `working` → `working/subagents`; else
   `working/working`.
6. Task `idle`: the main session's reason `budget_exceeded` or `credit_exhausted` (a credit stop) → `needs_decision/credit_empty`; otherwise
   `done/idle`.

A follow-up prompt is a new human input: everything before it no longer counts, so answering a question moves the
task out of `needs_decision` in the same transaction that stores the prompt.
A turn a person typed into the pane of a main session is a human input of rule 3a as well (addendum of 2026-12-14, section 10).

### 3. The agent reports by itself – and the platform notices without it
- Two operation types (03-api.md §9): `human.question` and `human.approval`, params `{question}` (1–4000 characters).
  The question travels sealed in the `operation.params` event like every operation's parameters; the hub sees the type
  only.
  The runner checks the length and ends the operation `succeeded` with `{}` at once; there is no duplicate window
  (idempotency key only).
  Only a main session may ask a person: a subagent's request is `denied` with
  `rights_denied` (a subagent reports to its main agent, [Idee 31](../KONZEPT.md#k-idee-31)).
  The harness rule
  (05-runner.md §8) tells the agent: when only a person can decide, ask with `request_operation` of one of these types
  and end the turn; do not ask in plain text and wait.
- Claude Code's own way of asking, the tool `AskUserQuestion`, would leave the session waiting in its terminal forever.
  The guest's PreToolUse policy recognizes the tool by its name (a formal check, no content is inspected) and turns
  the call into a `human.question` operation of the session (the question and its options sealed as usual), then
  denies the tool with a fixed sentence telling the agent that the person was asked and that it should end its turn.
- No content-derived signal goes to the hub: a turn that simply ends with a question in plain text is `done/idle`
  (the person sees it as "Finished – waiting for you" and is notified by `task.idle` as before).
  Everything else the
  platform notices without the agent's help follows from §2 alone: refused operations, failed sessions and guests, a
  workgroup without a device, an empty balance.

### 4. Consistency and volume
- Every writer that changes an input refreshes the record at the end of its transaction:
  `agent_hub.sessions.taskstate.refresh_task` and `close_task` (session transitions, prompts, scheduling) and the
  writers of operation states.
  The refresh first locks the task's attention row (`FOR UPDATE`, inserting it when
  missing) and only then reads its inputs, so under READ COMMITTED two concurrent writers serialize on that row and the
  later one derives from the earlier one's committed state.
  The row is always the last lock a transaction takes (no
  other lock is requested after it), so it adds no deadlock cycle to the lock order of the tasks area.
- A job (`attention.backfill`) derives the records of tasks that have none (tasks from before the migration, a lost
  row) in batches; it is idempotent.
- Reading is paged at the hub: `GET /v1/orgs/{org}/attention?category=…` returns at most 100 rows per page with a cursor,
  ordered by `since ASC, task_id ASC` for `needs_decision` (longest waiting first) and `since DESC, task_id DESC`
  otherwise, over the workgroups the caller reads (index on `org_id, category, since,
  task_id`); `GET /v1/orgs/{org}/attention/summary` returns the counters (with `open_total`, every open task), and
  `GET /v1/me/attention/summary` those of every org of the caller and their sums (HOME-TOTALS: the hub sums, the web
  client and the agent tool show the sums).
  The web client renders windowed lists
  (the building blocks of the chat bundling, HOT-05) and loads a subagent tree only when an entry is opened (the tree of
  `GET /v1/tasks/{task}`, at most 100 sessions, the rest counted).
  A volume test covers thousands of tasks and deep
  subagent trees.
- Stream frames `attention` are sent only when the record changed (category, reason, ref, seq or the subagent
  counters), never for a refresh that changed nothing; the client applies them in batches (at most one store update
  per 16 ms, HOT-05) and refetches the counters at most once per second.

### 5. Notifications: one per occasion
- New notification kind `task.attention` to the task owner (the responsible person), while the owner reads the
  workgroup, when a task enters `needs_decision` or `blocked`: once per occasion (`ref` = `<category>:<reason>:<seq>`).
  Causes that concern a whole workgroup (`device_missing`, `device_unreachable`, `no_capacity`) notify each owner once
  per workgroup and reason (`ref` = `<category>:<reason>:wg`) while an earlier such notification of that owner is
  unread, so one missing computer never sends fifty notifications.
  A further occasion of the same task notifies only once the previous
  `task.attention` of that task was read, so an agent that asks again and again does not flood its owner.
  A `blocked` record that comes from a failed task is
  already notified as `task.failed` and gets no second notification, and a failed task whose record needs a decision
  (empty balance, no computer) gets `task.attention` instead of `task.failed`; `task.idle` is not sent for a task whose record
  is `needs_decision` or `blocked`.
  Changed by the addendum of 2026-12-14 (section 10): a failed task whose record shows an open question or approval gets `task.failed` as well.
  Repeated derivations of the same occasion never notify twice.

### 6. Who sees what
- Rights: `org:member`, and only tasks of the workgroups the caller reads (the rule of `wg:read`); a workgroup the user
  cannot read never appears, not even in a counter.
  "Waiting for me" counts the `needs_decision` tasks the caller owns.
- New plaintext at the hub (added to `04-crypto.md` §7): the attention record (category, reason code, ref, times,
  counters) – a function of metadata the hub already holds – and the two operation types.
  Titles, questions and answers stay sealed and are opened in the client.

### 7. Agent access (E-04)
- The same situation through the API and `agent-platform`: `agent-platform status --attention [--org ORG]` (the
  counters and every `needs_decision` and `blocked` entry with title, workgroup, owner, reason and – for `question` /
  `approval` – the question, opened and verified locally) and `agent-platform task list --org ORG --state
  needs-decision|blocked|working|done [--mine]` (one category, all pages up to `--limit`); an answer is
  `agent-platform task prompt --task T --text …`, an approval `task prompt --task T --approve|--decline [--text …]`
  (the same prompt text as the web client, §8).
  Rows in `agent-parity.md`; the harness tool is the operation type
  itself (no new MCP tool).

### 8. Answers and approvals are ordinary prompts
- An answer is a follow-up prompt with the person's text.
  An approval is a follow-up prompt whose first line is
  exactly `Approved.` or `Declined.` (English, so the agent reads it the same in every locale), followed by a blank
  line and the person's comment when one was given.
  The agent continues in the same session (§4.6.3 of 03-api.md).
- Actions offered in the view (06-web.md §4.0) are the next step, never only an explanation (E-05): connect GitHub,
  assign a computer (admins), open the model settings; "Try again" only where a new attempt can help (`session_failed`,
  `guest_error`, `device_unreachable`, `no_capacity`); `credit_empty` says that the operator sets the balance
  ([E-14](../KONZEPT.md#e-14)) and offers "Continue" once it is set.

### 9. Change note (2026-12-04): what a client shows of a record is the hub's
Owner's decision of 2026-12-04: a business figure, state or rule is computed once, by the hub.
The `attention_row`
therefore carries, derived on every read (`agent_hub.attention.derive.served`; nothing stored, so records written
before read with the same values and need no backfill - except a `done/idle` record of a task that never had a session,
written before HOT-53, which `attention.recheck` re-derives once as `done/unstarted`, `none`/`todo`, as it has since
HOT-53), the one state word of the task (`agent_state`, 06-web.md §4.0)
with the kind of its "since" line (`since_kind`), the overview and the situation of an open task (`overview`,
`situation`), the next step of §8 (`next_action`; changed by rule E-78 point 6, pull request #960: `device_failed`
offers nothing, also for a task pinned to the failed device, which moves by itself, ADR-087 §3) and the person the record waits for (`waits_for`, the filter `mine`).
The rows of
`GET /v1/workgroups/{wg}/tasks` carry their record, and a waiting task's row its `waiting_action`.
The web client and
`agent-platform` show these values in their own words and compute none of them; until then the web client derived the
state word from the record, the main session and the task row, the lists of a tile and "mine" from category and
reason, and the next step from the reason, and the tool printed a group of four words of its own.
Contract note:
`contracts/changes/ATTENTION-STATE.md`.

### 10. Addendum (2026-12-14): a question stays open until a person answers it
Decided on 2026-12-14 by the orchestrating session on the owner's order ("make sure this does not happen again"), for the owner to correct.
Decision: a question to a person (`human.question`, `human.approval`) stays open and visible - `task show`, `task wait`, the task list, the notification channel - until that person answers or withdraws it, whatever turns the session takes meanwhile.
No way to withdraw a question exists today, so the person's answer is its only end.
It replaces the sentence of rule 3 that an agent which carries on after asking starts a new turn, so that its earlier question no longer counts.

The case: in task `01a27503-b883-7c71-9a7f-93cae1718a58` the main session asked `human.question` at 14:55:49 UTC and went idle at 14:56:02.
At 14:59:36 the platform woke it because a subagent's turn ended (a `working` transition with the reason `platform_prompt`).
From then on the question no longer counted as open, although nobody had answered, and an orchestrator watching with `task show` and `task wait` could not see that the task waited for a person.

The rule (`agent_hub.attention.derive` rule 3a, `agent_hub.attention.store`):
- A question is open from the moment it `succeeded` until the next input of a person reaches the task: a prompt (an answer, `Approved.` or `Declined.`), or a turn a person typed into the session's pane (`typed_prompt`, KONZEPT E-52).
- A turn the platform starts itself (`platform_prompt`: a subagent's finish, a branch keeper notice, a continuation) ends no question.
- The record shows the newest open question of any main session of the task, also of an earlier main session that failed or stopped, until a person answered.
- While the main session works in the turn in which it asked, the record shows `working` as before; once that turn ended the question shows and stays through every later turn of the platform, so the record does not change on such a turn and nobody is notified again (section 5: one notice per question).
- A second question asked in a later turn shows once that turn ended, as a new occasion with its own notice.
- An open question comes before the record of every other rule except rule 1 (`done/closed`): before every `blocked` record (a failed task, a quota wait, a hold by the urgency rule, a refused operation, a conflict), before a scheduling task that waits quietly, before `needs_decision/connection_missing` of a refused operation and before `needs_decision/merge` and `assigned`.
- The `needs_decision` reasons that need another decision of a person before the answer can run come before the question, whichever rule gives them (`derive.BEFORE_ANSWER`): `credit_empty` (rules 2, 2a, 3b, 4 and 6; in rule 2a for a main session held by the urgency rule, ADR-1148 section 7), `device_missing` (rules 2 and 4) and `quota_choice` (rule 2a).
- A report of the task as done (`task.complete`) does not end the question: the task is not booked while it waits for an answer (`agent_hub.tasks.completion`), and a closed task is `done/closed` as before.
- The record and the booking of a report read one definition of a person's input (`agent_hub.attention.store.person_input`): the newer of the task's newest prompt and the newest turn typed into the pane of one of its main sessions; so after a typed answer the record is `done/idle` and a later `task.complete` books the task.
- A failed task whose record shows an open question gets `task.failed` as well (section 5): the question was notified as `task.attention` when it opened, and the owner must still learn that the session failed.
- Cut-off: the rule takes no question asked before the instant the migration `20261214195512_open_questions` stored for every task that had a record then (`hub.task_attention.asked_since`), except the question the record still shows.
  So the deploy re-opens no question that the earlier rule had already closed, sends no new `task.attention` for it and turns no failed task from `blocked` to a question; a task created later has no cut-off.
- Cost: the open question is read through the partial index `operation_task_asked` (the succeeded questions and approvals of a task), and the typed turns through the partial index `session_transition_typed`, so a refresh reads only a task's questions and typed turns, never all of its operations or transitions.

`task wait` of the agent tool names `agent_state` and `next_action` as `task show` does.
A task that no longer works (`idle`, `waiting`, `failed`, `closed`) and whose record waits for a person's answer (`next_action` `answer` or `approve`) has settled at once, without the grace it waits for the final message of a turn.
Its queue is read as for every waiting task: a prompt still in it holds the wait, and `prompt_pending` is true when the time runs out first.
While the task still works with an open question (its agent works on in a turn the platform started), `task wait` waits as for every task, so a caller's loop never spins, and names the two fields once the task settled.
The web's task list and task page read the same record and need no change.

## Consequences
- The organization's home is the situation view; a compact prompt field with the workgroup selector stays at its top
  (reachable, no longer the main content) and the task overview (KOR-32) stays; both use the same row building blocks.
- Later packages add reasons (KOR-31 credit stop, KOR-41 "waits for a device", KOR-25 GitHub start) by a row in the
  enum and a rule in `derive`; their own areas stay theirs.
- Rollout order: hub first (migration, endpoints, backfill job), then the runner (operation types), then the golden
  (harness rule, `AskUserQuestion` turned into `human.question`).
  An old runner refuses the new types (`unknown_type`), an old golden never
  requests them; an old web client ignores the new endpoints and frames.

## Alternatives considered
- **Compute the categories in the client from task lists**: every client would page through every task of every
  workgroup (fails E-19) and the agent tool would need a second implementation.
- **A new event kind for the question**: would need a plaintext reason in an event header; an operation already has a
  visible type, an audit trail and a sealed parameter event.
- **Columns on `hub.task`**: the operation writers would have to lock the task row and change the lock order of the
  tasks area; a separate leaf row avoids that.
