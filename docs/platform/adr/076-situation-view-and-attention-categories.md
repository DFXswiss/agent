# ADR-076: The situation view – every task in one attention category the hub derives from metadata

Status: Accepted (2026-11-24)
Superseded in part by [ADR-538](538-a-runner-is-only-hardware.md) (2026-12-03, rule E-62): §3 - with the last steps of P7 the text of `human.question` and `human.approval` is sealed by the guest under the session key and written by the party open decision D-538-3 names for the session's events, which also checks its length; the runner sees only the type and the IDs (§4a).
Until then this decision holds as written.
Changed 2026-12-02 by [ADR-484](484-cloud-task-window.md): the local session of E-47 is removed, and with it the attention rule for a local main session (rule 4).
Changed 2026-12-04 (HOME-TOTALS, rule E-58 of the owner: a business figure is computed once, by the hub): the summary carries `open_total`, and `GET /v1/me/attention/summary` gives the counters of every org of the caller with their sums; clients show them and add nothing up (section 4).
Amended 2026-12-14 by [ADR-1189](1189-start-page-net-free.md): while the feature `start_net_free` is on, the start page `/o/:org` shows net free of DFX Workspace instead of the situation view; the situations are reached from its numbers and their sub-pages, and the badge of `needs_decision_mine` stands on "Tasks".
Of the situation view that start page shows the numbers of the situations without their tasks (ADR-1189 §9).
Amended 2026-12-17 by [ADR-1490](1490-the-hub-supervises-unfinished-pull-request-work.md) §4: rule 6 gets the reason `blocked/pulls_unfinished` (ref: the main session), after `conflict_untold` and before `needs_decision/merge`, for an idle task whose newest supervision row is an escalation under the newest input of a person.
Amended 2026-12-31 by [ADR-1517](1517-no-open-pull-request-without-a-working-session.md) section 10: `blocked/pulls_unfinished` also holds for an idle task whose open pull request got every wake of its state without a change, until an agent no longer has its next step.
The new reason `blocked/pulls_unheard` (ref: the main session), after `pulls_unfinished`, holds while the device of the main session takes no notice of the hub, and its `since` is the beginning of that silence.
A failed task keeps the reason of its failure (rule 2); while its wakes are used up as well, its `blocked` record says so beside that reason (the field `pulls_unfinished` of the `attention_row`).
Amended 2026-12-22 by [ADR-849](849-deploy-approval-by-link-confirmed-with-a-passkey.md) §7: an open deploy request has one attention record per person to ask (`hub.deploy_attention`, `needs_decision/approval`, notified once as `deploy.attention`), shown in the situation view and "Waiting for me" like a task's record and counted in `needs_decision` and `needs_decision_mine` (section 6).
Amended 2026-12-26 by [ADR-2911](2911-sessions-ask-nothing-open-steps-for-a-person.md): no session asks a question any more (section 3), so `needs_decision/question` and `needs_decision/approval` of a task show only what was asked before; what only a person can do is a task that waits for that person (`needs_decision/assigned`) until it is closed.
Amended 2026-12-26 by pull request #2861: an idle task with an open pull request of its own is `needs_decision/merge` only while a person's merge is all that is missing; else it is `done/pull_*`, which names what is missing (section 2, rule 6a).
Amended 2026-12-31 by [ADR-4685](4685-the-end-or-the-loss-of-a-step-wakes-its-task-once.md): rule 6 gets the reason `blocked/wake_undelivered` (ref: the main session), before `conflict_untold`, for an idle task whose agent the hub could not wake for the end of a step.
Right after it come `blocked/wake_pending` and `blocked/wake_unknown` (ref: the main session, `since`: the end of the step, state word and situation `paused`) while the hub is still waking that agent, the second one while its device is away; neither notifies anybody.
Changed 2026-12-31 by rule [E-106](../KONZEPT.md#e-106): the category `working` of sections 1 and 2 loses every reason that names a wait, among them `model_retry`, `github_wait`, `starting` and `queued`; [ADR-4759](4759-a-wait-has-a-state-of-its-own.md) builds it with the categories `pending` and `unknown`.
[ADR-4686](4686-a-refusal-of-the-model-provider-never-leaves-a-task-standing.md) section 4 has done it for `model_retry` (now `blocked`) and moved `model_refused` to `needs_decision`.
Amended 2026-12-31 by [ADR-4783](4783-a-task-says-why-it-stands-still.md): the record stores what the hub does next and since when nothing of the task has worked.
`since` begins again when the reason inside `needs_decision` or `blocked` changes, so the lists order such a task by its present reason.
Rule 6 gets `pending/device` in place of `done/idle` and of an end nobody could prove while a prompt of the resting task waits for its computer (ADR-4783 section 2).
Amended 2026-12-31 by [ADR-4681](4681-the-hub-closes-delivered-tasks.md) section 7: rule 6 gets the reasons `blocked/ended_early` and `blocked/end_unchecked` (ref: the main session) in place of `done/idle`, for a turn that stopped before its work was finished and for one nobody could check.
Its sections 2 and 8 add `blocked/result_unread`, `blocked/pull_missing`, `blocked/terminal_open`, `blocked/files_unsaved` and `blocked/files_unknown`, for a task the hub leaves open because a close may lose something.
These five and `end_unchecked` have the state word `unknown`, count as `stuck` and start no notification.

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
  inside `working` changes neither `seq` nor `since`, so the lists do not reshuffle; since
  [ADR-4783](4783-a-task-says-why-it-stands-still.md) `since` is the beginning of the present reason: another reason
  inside `needs_decision` / `blocked` begins its own, and so do a wait and the work after it), `subagents_total`,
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

   Rule 6a: an idle task with an open pull request of its own (amendment of 2026-12-26, `agent_hub.attention.pulls`): the hub looks at each of them with what it keeps already, its row (`hub.core_pull`) and the stored merge decision for exactly its current head and state (`hub.core_pull_decision`), and asks nobody.
      A pull request the hub knows as merged or closed does not count.
      For each the first of these holds, and with several the record names the one furthest from its merge:
      - `done/pull_unread`: the hub keeps no row of it (the link is not named yet, or its repository is not listed and no review of it is recorded), or it does not know GitHub's state of it;
      - `done/pull_late_<cause>`: the hub did not start the review of its head, or its light checks after a clean Review 1, within 15 minutes, one reason per cause (ADR-1417, addendum "A review needs no fresh read");
      - `done/pull_many_rounds`, `done/pull_job_again`: it had ten or more rounds of defects and repairs, or the same job came again three times or more without a result ([ADR-4718](4718-every-round-of-a-pull-request-counts.md));
      - `done/pull_draft`: it is a draft;
      - `done/pull_conflict`: it has a conflict with its base;
      - `done/pull_checks_red`: a check of its head or of GitHub's merge commit failed, also the judgement of its migrations; migrations the hub could not read are no failed ones;
      - `done/pull_hub_merge`: nothing is missing and the hub merges it by itself (the workgroup has a merge account and nothing is set off), also under a person's merge order;
      - `needs_decision/merge`: nothing is missing but a person's merge.
        That holds as well when all that is open keeps only the hub from merging (a protected path, a branch of a fork, a base the hub does not merge into), and when the hub's own merge of this head was refused, stopped or could not be handed over;
      - `done/pull_review_defects`: a review of its head found defects, or a reviewer requests changes;
      - `done/pull_review_missing`: a review that is asked for is missing at its head;
      - `done/pull_checks_running`, `done/pull_checks_missing`: the checks of its head run, or did not run;
      - `done/pull_person`: the hub keeps a wait for a person on it (`hub.pull_person_wait`);
      - `done/pull_held`: another condition of the decision is open, for example a frozen organization or a quiet time of the link;
      - `done/pull_undecided`: the hub has no decision for its head yet.
      The distance from the merge is the order `PULL_LACKS` of `agent_hub.attention.derive`: a late start of the hub, draft, conflict, checks red, review with defects, review missing, checks missing, checks running, person, held, undecided, unread, merge by the hub, merge by a person.
      A refresh of a record reads at most ten pages of the open links of its task, a little over 500, the newest first; the job `attention.recheck` reads every link, page by page.
      A task with more is at best `done/pull_unread` until the job read it, also after each further turn of work; otherwise a refresh keeps what the job found.
      The record of a failed task whose wakes are used up keeps its failure as the reason, so a refresh takes what it says beside it (`pulls_unfinished`) for the links it does not read, and the job reads every link of such a task whether the record says so or not.
      A pull request of a repository the hub does not list is read from its review records (`hub.pull_record_pull`) while the hub keeps those, and from GitHub's state where the hub reads it.
      The task waits for its user only with `needs_decision/merge`; every `done/pull_*` record lies in the overview `no_agent`, asks nobody and sends no `task.attention`.
      A push to the base makes the hub decide again although the pull request did not change: for at most ten minutes after the newest change of its row, a record keeps `merge` instead of `done/pull_undecided` when the hub found this head ready before and the pull request was linked before the record was written, so neither a later head nor a later pull request ever takes it.
      The stored decision itself names the head it last found ready (`ready_sha`) and keeps it only while the next decisions of the same head wait for GitHub's state.
      `pull_hub_merge` stays likewise for a task with one open link.
      Outside the core repositories no reason is kept: until the hub read GitHub's merge state again, the record names `done/pull_undecided`.
      There the hub's hold and its merge request count only for the base GitHub names now.
      A request of the hub that waits, runs or merged comes first (`done/pull_hub_merge`); otherwise an earlier pull request that is open again is `done/pull_held` at once.
      A request that ended without the merge leaves it to a person, unless the hub's newest build or the refusal names a condition a person's merge waits for as well (`done/pull_held`).
      A release base there is a person's merge only once no such condition is open.
      What the row itself says is missing, a wait for a person the hub keeps as well, is named at once.
      A check of GitHub's merge commit that is newer than the facts of the decision and did not pass ends the decision; a failed check of that commit is named also beside a newer one that runs.
      The row and the decision change without an event of the task, so the event that changed the pull request brings the record up to it (`attention.jobs.follow`, [ADR-1517](1517-no-open-pull-request-without-a-working-session.md) section 12).
      The job `attention.recheck` compares them with the stored records every minute as the safety net.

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

Changed by [ADR-2194](2194-sessions-work-their-task-through-to-the-end.md) (2026-12-23), where the switch `work_through` is on: `human.question`, `human.approval` and `person.request` of a main session name one reason of a closed list (`sign_in`, `missing_access`, `reserved_approval`,
`order_conflict`) or are refused `question_needs_reason`; `AskUserQuestion`, which carries no reason, is denied by the guest of a session whose start held the hub's question rule and no longer turned into a `human.question`.
A turn that ends with a question in plain text, an announced next step or open work may now reach the hub as one signal derived from the content in the guest, the kind of the early stop alone (`session.stopped_early {rule, cause, at}`, never the text), and the hub continues such a session within a bound; a turn that ends otherwise is `done/idle` as before.
Changed by [ADR-4681](4681-the-hub-closes-delivered-tasks.md) section 7 (2026-12-31): once such a turn has rested 15 minutes the record says so, `blocked/ended_early`, and `blocked/end_unchecked` where nobody checked the end of that turn.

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
  Changed by [ADR-2911](2911-sessions-ask-nothing-open-steps-for-a-person.md) (decision 5) for an open step (`needs_decision/assigned`):
  the notice of the step and the one of what its agent waits for each hold back only their own kind while unread,
  and the step holds back `task.idle` and `task.failed` only while its agent waits for credit, a computer or model quota.
  Repeated derivations of the same occasion never notify twice.

### 6. Who sees what
- Rights: `org:member`, and only tasks of the workgroups the caller reads (the rule of `wg:read`); a workgroup the user
  cannot read never appears, not even in a counter.
  "Waiting for me" counts the `needs_decision` tasks the caller owns; since ADR-849 section 7 both `needs_decision`
  and `needs_decision_mine` also count the caller's own records of open deploy requests.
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
- A question is open from the moment it `succeeded` until the next input of a person reaches the task: a prompt (an answer, `Approved.` or `Declined.`), or a turn a person typed into the session's pane (`typed_prompt`, [E-52](../KONZEPT.md#e-52)).
- A turn the platform starts itself (`platform_prompt`: a subagent's finish, a conflict notice of the watch - a branch keeper notice until ADR-1316 P9a -, a continuation) ends no question.
- The record shows the newest open question of any main session of the task, also of an earlier main session that failed or stopped, until a person answered.
- While the main session works in the turn in which it asked, the record shows `working` as before; once that turn ended the question shows and stays through every later turn of the platform, so the record does not change on such a turn and nobody is notified again (section 5: one notice per question).
- A second question asked in a later turn shows once that turn ended, as a new occasion with its own notice.
- An open question comes before the record of every other rule except rule 1 (`done/closed`): before every `blocked` record (a failed task, a quota wait, a refused operation, a conflict), before a scheduling task that waits quietly, before `needs_decision/connection_missing` of a refused operation and before `needs_decision/merge` and `assigned`.
- An open question also comes before a hold by the urgency rule (`blocked/urgency_hold`, ADR-1148).
- The `needs_decision` reasons that need another decision of a person before the answer can run come before the question, whichever rule gives them (`derive.BEFORE_ANSWER`): `credit_empty` (rules 2, 3b, 4 and 6), `device_missing` (rules 2 and 4) and `quota_choice` (rule 2a).
- `credit_empty` of rule 2a, for a main session held by the urgency rule (ADR-1148 section 7), comes before the question as well.
- A report of the task as done (`task.complete`) does not end the question: the task is not booked while it waits for an answer (`agent_hub.tasks.completion`), and a closed task is `done/closed` as before.
- The record and the booking of a report read one definition of a person's input (`agent_hub.attention.store.person_input`): the newer of the task's newest prompt and the newest turn typed into the pane of one of its main sessions; so after a typed answer the record is `done/idle` and a later `task.complete` books the task.
- A failed task whose record shows an open question gets `task.failed` as well (section 5): the question was notified as `task.attention` when it opened, and the owner must still learn that the session failed.
- Cut-off: the rule takes no question asked before the instant the migration `20261214195512_open_questions` stored for every task that had a record then (`hub.task_attention.asked_since`), except the question the record still shows.
  So the deploy re-opens no question that the earlier rule had already closed, sends no new `task.attention` for it and turns no failed task from `blocked` to a question; a task created later has no cut-off.
- Cost: the open question is read through the partial index `operation_task_asked` (the succeeded questions and approvals of a task), and the typed turns through the partial index `session_transition_typed`, so a refresh reads only a task's questions and typed turns, never all of its operations or transitions.
  Whether the task has an open link of a session or a running operation, and its main session's newest `working` transition, are each asked as one row in the order of an index that leads with the key (the partial indexes `pr_link_task_open` and `operation_task_running` of migration `20261222232441_attention_inputs_open`, and the transitions' primary key).
  A correlated lookup is planned from the column's distinct values, not from the task, so an `EXISTS` scanned all 1,000,000 links of another task (120.2 ms on develop 57db10d, ADR-1191); an ordered lookup reads at most one index entry.

`task wait` of the agent tool names `agent_state` and `next_action` as `task show` does.
A task that no longer works (`idle`, `waiting`, `failed`, `closed`) and whose record waits for a person's answer (`next_action` `answer` or `approve`) has settled at once, without the grace it waits for the final message of a turn.
Its queue is read as for every waiting task: a prompt still in it holds the wait, and `prompt_pending` is true when the time runs out first.
While the task still works with an open question (its agent works on in a turn the platform started), `task wait` waits as for every task, so a caller's loop never spins, and names the two fields once the task settled.
The web's task list and task page read the same record and need no change.

### Addendum 2026-12-14: a main session that only rests leaves the task waiting

Case: task `01a27503-b883-7c71-9a7f-93cae1718a58`, 2026-12-14 UTC.
Its idle main session was paused `device_restart` at 15:21:48 when its VM stopped and failed `agent_exited` at 15:24:15, its idle subagent one second later.
When the VM ran again, the guest's restart hook found the panes gone; after a restart the guest refuses every resume of a session it ended.
The task showed `failed` (`blocked/session_failed`, notification `task.failed`) although nothing was wrong with the work: the session only needed its next prompt.
ADR-371's recovery made no attempt, as it says: the turn had ended and nothing waited.

Decision, taken on 2026-12-14 by the orchestrating session on the owner's standing order, for the owner to correct: an idle main session that ends with `agent_exited` leaves the task waiting, not failed; the restored session starts with the next prompt or a conflict notice of the pull request watch.
The rule is the task state's, so every reader follows it: the newest main session failed `agent_exited` while its turn had ended, and nothing of it is open (`agent_hub.sessions.recovery.rests`).
Its turn had ended when the transition before the failure is `idle`, or `suspended` with `device_restart` or `vm_lost`, in either order of the guest's report and the runner's pause, which the hub cannot tell apart.
Nothing of it is open when its newest turn was not cut off, no prompt of it is undelivered and the runner owed it no continuation of a turn a model error ended.
Nothing of it is open also means that no work below it was open when its rest began, the transition after its newest `working` (`agent_hub.sessions.recovery.open_below`).
Open work below it is a subagent of its tree whose newest turn had not ended by then (it worked, had not taken its first instruction, or the platform cut its turn), unless that subagent had ended before the rest began.
Open work below it is also an operation of its tree that was not final by then (`received`, `accepted`, `executing`, or final only later).
Such work does not let the session rest: the runner stops the subagents of a failed session and their end pings no ended parent, and the runner finishes an operation of a failed session but its `operation.finished` wakes only a live main session, so nothing would wake the task.
Until task 01a29fc0 such a task stayed `failed`; since the ADR-371 addendum of 2026-12-22 on an agent that exits while its session rests, the hub starts the session again with its last instruction (`agent_hub.sessions.recovery.repeats_open`), and the task is `scheduling` with the reason `recovering`.
A task whose session failed so after a credit, budget, model-quota or model-switch pause after its turn is a failed task like any other: its record is `blocked/session_failed`, or the open question first (section 10, rule 3a), and `task.failed` is sent in both cases.
A session a person stopped is `stopping` before it fails (`agent_hub.tasks.service.control`), so its turn never counts as ended this way.
The continuation is the one the hub knew when the session ended: the hub keeps `session.retry_wait_until` of an ended session (`agent_hub.models.outbox.LIVE_ONLY`), because the runner reports null when it drops the continuation of a failed session.
Such a task shows `failed` and stays `failed`; its continuation is lost with the session and a person's next prompt goes on.
Then the task is `idle` like after any ended turn (`agent_hub.sessions.derive.task_state`): rule 2 does not apply, the record is the one rule 3 or rule 6 gives (`done/idle`, the state word `result`, or an open question, a pull request waiting for its merge), and `task.failed` is not sent.
An open question of the resting session shows by rule 3a of section 10 and stays until a person answers it; since the task did not fail, the owner gets only the question's `task.attention` of when it opened, neither `task.failed` (which section 10 adds for a failed task with a question) nor `task.idle`.
The session row keeps `failed` and its reason: the hub does not rewrite what a device reported (E-66), and the runner passes the guest's report on unchanged (E-76, ADR-820).
A prompt to such a task starts a new main session restored from the newest context checkpoint, as after every ended main session (ADR-072).
A conflict notice of the pull request watch starts one as well (`agent_hub.contexts.watch`, ADR-608).
A due run of the task's monitor starts one as well while the mode `monitor` is on (`agent_hub.monitorops.placement`, job `monitor.sweep`, ADR-940 section 3).
The monitor starts none after a person's stop sent to the session.
After a session the monitor itself started that `failed`, it starts the next one only after a backoff (30 s, 120 s, then 600 s, the spacing of the hub's automatic next attempt) and at most three of its own within an hour ([ADR-1495](1495-monitor-self-heal-deadman.md) section 1); at that cap its monitor goes `stale` and its owner is told, as ADR-940 and ADR-1495 section 2 say.
A stop sent to a session that had already failed moves nothing: the task stays `idle` and its next prompt still starts a new main session.
Its audit row `session.control` makes the pull request watch read the session as stopped by a person (`agent_hub.sessions.failover.held`), so a conflict notice then waits for a person instead of starting one.
A live session is told of new things by three ping kinds (`agent_guest.pings.KINDS`); for a resting task each goes as follows:

- `subagent.finished`: a subagent turn that had ended before the rest was seen by the main session before its turn ended, so its answer is in the conversation the next session restores; for a turn that had not ended the hub starts the session again (above).
- `operation.finished`: an operation that was final before the rest was answered in the turn, and its result is in the restored conversation; for one that was not the hub starts the session again (above).
- `whiteboard.entry`: it never wakes an idle session, a live one sees it with its next prompt; for a resting task an entry is not handed over, neither one pinged before the failure nor one written later (the hub pings no failed session), and the next session sees it only when it reads the whiteboard.

No wake-up other than the prompt, the conflict notice and the monitor's run starts a session for a resting task yet; these kinds are open:

- the continuation of a turn a model error ended (`agent_runner.model.retry`): the task stays `failed`, and whether ADR-371 repeats such a turn needs a decision;
- the continuation after a credit pause (`agent_runner.billing.pause`): it belongs to a session `suspended` with `credit_exhausted`, which never rests by this rule;
- a terminal request: the hub refuses the terminal of an ended session, and starting a session from it needs a contract change;
- the answer to a moved target branch: since ADR-1316 P9b the hub decides it (`agent_hub.movedtarget`) and lists it as a notice of the kind `moved_target` only for a live session on its device (before, `agent_runner.github.moved_target` detected it there);
- the wake of a working-mode driver (`agent_runner.modes.drivers`): it waits on the device for the task's next main session and is not carried to another device;
- the answer to a `person.request` (`agent_hub.notifications.rules.ping_asker`): it pings only a live asking session;
- a whiteboard entry for the task (`whiteboard.entry`, above): it is not handed over to the next session.

Unchanged: ADR-371 (a session cut off mid-turn gets the hub's attempt, and an idle session with nothing to take gets none - "a session without an instruction would only wait"), a subagent's own failure (a child has no checkpoint and fails at once, which tells a parent that has not ended), every other failure reason and a session a person stopped.
A main session that failed while a subagent or an operation below it was at work kept the task `failed` until the ADR-371 addendum of 2026-12-22 (task 01a29fc0); since then the hub starts it again with its last instruction (above).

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
