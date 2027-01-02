# ADR-906: Work management – workflows, issue types, keys, boards, sprints, a timeline, a query language, reports, automation, watchers and time logging on top of the captured tasks

Status: Accepted (2026-12-10) as the design of rule E-77: its decisions and the boundaries of its work packages.
Not built.
The packages WM-01 … WM-26 ([work-management-work-packages.md](../work-management-work-packages.md))
build it behind the feature switch of section 11, and each of them settles its own routes, contracts, database
changes, pages, commands and tests in its own pull request and amends its section here.
Extends
[ADR-107](107-captured-tasks.md), [ADR-108](108-task-dashboard.md), [ADR-455](455-jira-like-tickets.md),
[ADR-642](642-every-view-in-one-place.md) and [ADR-765](765-header-without-navigation.md); none of them is
superseded, and the statements of existing documents the design changes are listed at the end of the Context.
The
open decisions of the owner are section 14.
Amended 2026-12-26 by [ADR-1516](1516-open-pull-request-overview-from-an-organization-setting.md) section 12: the full lists named here read their further pages while scrolling, and no "Load more" exists.
Amended 2026-12-31 by [ADR-4749](4749-a-full-access-agent-is-never-restricted-compared-with-its-person.md): for the rules of section 8, a change by a person's agent with full access has that person as its actor; built with pull request #4749 (`agent_hub.automation.engine`).

- [KONZEPT](../KONZEPT.md): [E-77](../KONZEPT.md#e-77), [E-41](../KONZEPT.md#e-41), [A22](../KONZEPT.md#a-22), [E-04](../KONZEPT.md#e-04), [E-26](../KONZEPT.md#e-26), [E-50](../KONZEPT.md#e-50), [E-58](../KONZEPT.md#e-58), [E-61](../KONZEPT.md#e-61), [E-62](../KONZEPT.md#e-62), [E-66](../KONZEPT.md#e-66), [E-67](../KONZEPT.md#e-67), [E-70](../KONZEPT.md#e-70), [E-76](../KONZEPT.md#e-76)
- Deviates from DESIGN.md: no
- Summary: The captured tasks become a work management that a person who knows Jira finds their way around at once.
  This ADR fixes eleven decisions – workflows and statuses; issue types, hierarchy and keys; rank and boards; sprints; dates and the timeline; the query language; reports and dashboards; automation; watchers, notifications and time; navigation and design; the feature switch – and the invariants every package keeps.
  The hub holds IDs, codes, numbers and times and computes every figure; every name and text stays sealed; nothing is deleted; existing data and older clients keep working

One pull request adds one ADR number ([README.md](README.md)), so the eleven decisions are the sections 1 to 11 of
this one ADR.
Each section states the decision, where each datum lives, what stays compatible, what is archived
instead of deleted and the alternatives rejected.
It states no route, field, table, bound, page address, command or
test: those are settled by the package named in the section's last line, in that package's pull request, which
amends the section with what it built.

## Context

The owner ordered ([E-77](../KONZEPT.md#e-77)) that anyone who knows Jira finds their way around agent.dfx.swiss at
once – the same concepts, the same places, the same flows, with an agent that can execute any ticket as the extra –
and that the platform builds on what it has and does not duplicate it.

**What exists and is built on** (places with file and line: section 13):

- Existing: A task is captured like a ticket, without an agent; it has one of the three status codes `todo`, `inProgress`, `completed`, an urgency, an assignee and a topic, whose name is a sealed profile of the organization; `completed` closes the task; one route writes these fields
  - Decided in: [ADR-107](107-captured-tasks.md)
- Existing: A topic has custom fields; labels; links between two tasks (`relates`, `blocks`, `duplicates`); the table with groups; saved, shared views; the history of a task from audit rows and signed events; the bulk import
  - Decided in: [ADR-455](455-jira-like-tickets.md)
- Existing: The task overview with its three modes list, table and board – the board places each task by the hub's overview of its agent: waiting, working, no agent, closed –, its filters, counters and orders, counted by the hub
  - Decided in: [ADR-108](108-task-dashboard.md)
- Existing: The number of a task in its organization, the handle `#<number>`
  - Decided in: [ADR-095](095-main-agents-with-names.md)
- Existing: The bounded scan: a search over sealed values opens a bounded number of rows and says how many it searched
  - Decided in: [ADR-086](086-volume-resilience.md)
- Existing: The navigation tree with one place per view; a header without navigation
  - Decided in: [ADR-642](642-every-view-in-one-place.md), [ADR-765](765-header-without-navigation.md)
- Existing: The building blocks of calm pages and their criteria C1–C15
  - Decided in: [ADR-796](796-calm-pages.md)
- Existing: Three environments, each following its branch; a switch per environment in a versioned file
  - Decided in: [ADR-758](758-three-environments-each-follows-its-branch.md), [ADR-871](871-agent-dfx-swiss-the-only-approval-authority.md) §6

**The owner rules the design keeps.**
Each is cited here once; the sections and the invariants of section 12 apply
them.

- **Zero knowledge** ([ADR-003](003-zero-knowledge-hub.md),
  [ADR-046](046-hub-columns-against-the-visibility-list.md)): a hub column holds an ID, a code of a closed list, a
  number or a time.
  Every name and every text people write is sealed in an event the hub cannot open.
- **The hub does not delete of its own accord** ([E-66](../KONZEPT.md#e-66)).
  That whatever this design lets people remove is archived, ended or voided and stays stored is a choice of this design: E-66 does not forbid a deletion by a person.
- **The hub computes, and the frontend shows what the database holds** ([E-58](../KONZEPT.md#e-58); `CONTRIBUTING.md`,
  "The frontend shows what the database holds"): a figure is computed once, by the hub, and a page shows the hub's
  answer.
- **Nothing twice** ([E-67](../KONZEPT.md#e-67)) and **every view in one place** ([E-61](../KONZEPT.md#e-61)).
- **Calm pages** ([E-70](../KONZEPT.md#e-70)): a board, a backlog and a timeline are pages like every other.
- **A device is only hardware and decides nothing** ([E-62](../KONZEPT.md#e-62), [E-76](../KONZEPT.md#e-76)), and
  **everything is stored centrally** ([E-50](../KONZEPT.md#e-50)).
- **Parity** ([E-04](../KONZEPT.md#e-04), [E-26](../KONZEPT.md#e-26)): every function is reachable with the agent
  tool and the API, not only in the web client.
- **A switch per environment:** new features are on in `develop` and off in staging and production (section 11).

**Not on the base.**
The order lists mentions among what exists.
On the base nothing mentions a person:
`web/src/core/github/mention.ts` is the composer's check whether a prompt refers to GitHub.
Mentions are new
(section 9).

**Terms.**
A *topic* is what Jira calls a project; which word the user interface uses is the open decision D-906-1,
and this ADR says "topic" for the data and "project" only where it speaks of that decision.
The *category* of a
status is one of the three existing status codes.
The *task overview* is the page of all tasks of ADR-108.

**Statements of existing documents the design changes.**
The design changes each at the level of a decision; the
package named turns the text itself, in its own pull request (invariant 14).

- Document: ADR-107 §1; 03-api.md §4.6 (the task row's `status`); agents.md (the ticket commands)
  - Its statement: a task's status is one of three codes
  - Changed by: the codes become the category of a status of a workflow (section 1)
  - Package: WM-02
- Document: ADR-108 (its summary, §3 and Consequences); ADR-455 §5; ADR-642 §6 ("Kept, with the reason"); 06-web.md §5.1a; agent-parity.md, the rows of the task overview, the task dashboard and the table
  - Its statement: the view switch presents the rows as list, table or board ("List | Table | Board") and names its third mode "Board"
  - Changed by: the mode stays and gets a label of its own once a status board exists (section 3)
  - Package: WM-20
- Document: ADR-108 §3; 06-web.md §5.1a
  - Its statement: Home links to the task overview as "Dashboard of all tasks"
  - Changed by: in the product "Dashboards" names the pages of gadgets, and the Home link takes the overview's name; documents that call the task overview the task dashboard are not renamed (section 7)
  - Package: WM-24
- Document: ADR-455 §5, §5a; 06-web.md §5.1a
  - Its statement: the table sorts by every order but the hub's three over the loaded rows and counts its groups over the loaded rows
  - Changed by: sorts and group counts over a hub value are the hub's; over a sealed value they stay as they are (invariant 7, D-906-11)
  - Package: WM-25
- Document: ADR-455 §6 ("Day ranges are local"); 06-web.md §5.1a
  - Its statement: both clients evaluate the table's range filters over the number, the creation and the last activity themselves, over the loaded rows, a day being the reader's local day
  - Changed by: these ranges over values the hub holds become the hub's: they are sent as a query, and the hub evaluates a day range for the time zone the request names (section 6, invariant 15); while the switch is off the table keeps today's behaviour (invariant 11)
  - Package: WM-25
- Document: ADR-642 §2; 06-web.md §12.1
  - Its statement: the navigation tree
  - Changed by: gains the pages of work management (section 10)
  - Package: each web package, for its page
- Document: ADR-765, decision 2
  - Its statement: "The header holds the brand, the header items (credit, organization, bell, notices) and this entry, and no other link"
  - Changed by: the header gains two actions, a search and "Create"; it still holds no navigation (section 10)
  - Package: WM-18
- Document: The concept, [§2 point 6](../KONZEPT.md#k-2-b6) and [§12 point 1](../KONZEPT.md#k-12-b1); `01-requirements.md` R-2.10, R-12.2; `00-overview.md`, the glossary entry "Task"; `07-testing.md` E2E-08
  - Its statement: there is no project level
  - Changed by: only if the owner decides D-906-1 for (a): a topic is shown as a project; the concept's part A keeps its wording and a rule of part B replaces the two statements
  - Package: WM-18 for the requirements, the glossary and the tests

The table names the places a search of `docs/` on `develop` at `0f1b51e5` found for each statement; the package that
changes a statement searches again when it does (`REVIEW.md`, "A changed rule, an old text") and turns every place it
finds.
Records of their time – acceptance, decisions, status files, and status rows such as K-16 of
`01-requirements.md` – are not rewritten.

Unchanged, although the design builds beside them: the tabs of the task page
([ADR-105](105-claude-code-view-as-task-default.md)) – the two columns of section 10 are the layout of its tab
"Details" –, and the dark page "Claude Code" of a task ([E-43](../KONZEPT.md#e-43)), which keeps its look in both
themes.

## Decision

### 1. Workflows and statuses

**Decision.**
A status is an entry of a workflow and belongs to one of three categories: to do, in progress, done.
The three existing status codes stay and become the category.
Those three words are the order's; what the client
calls a category is the word it has for the code today (06-web.md §5.1a: "To do", "Begun" – not "In progress" –,
"Completed") and is not changed here.
A workflow is a set of statuses and of transitions
between them; a topic uses a workflow of its own or one it shares with other topics, and a topic without one, like a
task without a topic, uses the built-in default workflow.

- **The default workflow is built in:** its statuses are the three categories, every transition is allowed, and it
  needs no stored rows.
  Every existing task is in it without a change of its data, which is the migration without
  loss the order asks for.
- **Every workflow has one default status per category.**
  "The task is in category X" therefore always names a
  status, in every workflow.
- **Transitions and conditions.**
  A transition leads from one status, or from every status, to a status and may
  carry conditions from a closed catalog that the hub can judge over IDs, codes and numbers (an assignee is set, a
  resolution is given, the children are done, and the like).
  A package whose data a condition needs adds that
  condition to the catalog.
  No condition looks at the tasks that block a task: a `blocks` link may lead into a
  workgroup the caller cannot read, so such a condition would tell of an unreadable task or be judged over a part
  of the blockers (open decision D-906-9).
- **The hub enforces.**
  A status changes only through the hub, in the transaction that changes it; the hub refuses a
  move no transition allows or whose condition fails and says which.
  The hub also answers which moves a task may
  take now, so no client judges a transition.
- **Resolutions** are one list of the organization that every workflow offers; a task takes one when it enters a
  done status and loses it when it leaves; a built-in resolution always exists.
- **The agent's state stays separate.**
  The state of a task's agent and its situation (ADR-108) never derive from a
  workflow status, and a status never starts an agent.
  A change into a done status closes the task, as `completed`
  does today, and no other status change touches a session.
  Both are shown side by side.
- **The hub's own status changes always apply.**
  The first prompt of a captured task, a close and a reopening follow
  facts that have happened; they move the task to the default status of the target category without a transition
  or condition check (open decision D-906-10 for the close paths).
- **Changing configuration never leaves a task without a valid status.**
  Which status takes over the tasks of a
  status that goes is part of the workflow's configuration: whoever may configure the workflow (D-906-2) names, when
  archiving a status or giving a topic another workflow, the status of the same category that takes over, and where
  none is named the default status of that category does.
  The hub then moves every task concerned to it (the
  container rule of invariant 1); a task's category never changes by configuration.
  A rule or a board that names a
  status which then goes is handled in the same change and never becomes silently different.
- **A task moved to a topic with another workflow** keeps its category; its status becomes the default status of
  that category in the target workflow, unless it is a status of that workflow already or the person names one of
  the same category.

**Where each datum lives.**

- Datum: a workflow's structure: statuses with category and order, transitions, condition codes; the resolutions; which workflow a topic uses
  - Where: hub tables
  - In clear for: the hub (IDs and codes)
- Datum: a task's status, its resolution, the time of its last status change
  - Where: the task's row at the hub
  - In clear for: the hub
- Datum: the names of workflows, statuses, transitions and resolutions
  - Where: sealed events of the organization
  - In clear for: members of the organization

A reader without the organization key sees a status by its category (invariant 16).

**Compatible.**
The status code of a task keeps its three values and its meaning; it is what an older client, the
import, a saved view, the existing counters and a previous hub release read and write.
Writing a status code means
"move to the default status of that category" and, under the default workflow, is exactly today's behaviour.
A
previous hub release that writes a status code on the new schema leaves a valid row: the hub repairs what such a
write leaves behind and never refuses it.
The new refusals can reach an older client only in a topic to which
whoever may configure (D-906-2) gave an own workflow.

**Archived, not deleted.**
Workflows, statuses, transitions and resolutions are archived; a default status is never
archived, and a workflow a topic still uses is not archived: the topic is given another workflow first.

**Rejected.**
*Status names as hub columns:* the first plaintext names at the hub.
*Seeded default rows per
organization:* the three codes stay what older clients and a previous release write, so a seeded status row beside
them would be a second truth of the same state.
*Transitions checked by the clients:* two implementations that an
agent or an older client skips.
*A task state per status:* ADR-107 already rejected mixing a person's bookkeeping with
the agent's state.

Settled by the package WM-02 in its own pull request (the editor by WM-19, the status control by WM-08): routes
and their fields, rights per route, audit and read actions, contracts, database tables and indexes, bounds, pages and
their routes, commands and options, tests.

**Built by WM-02** (amendment of this section; the contract is 03-api.md §4.6.7, the tables 02-data-model.md §2.4.6,
the contract changes `contracts/changes/WM-02.md`).

- **The one stored form of a default status.**
  A task's row holds its category in `status` and an own status in
  `status_id`; `status_id` NULL is the default status of the category, in an own workflow and in the built-in default
  workflow alike.
  So no existing row changes, a writer that knows only the status code leaves a valid row, and a topic
  that gets a workflow moves no task that stands in a default status.
  The row is answered as it is stored; the
  transitions read answers the effective status ID.
- **Integrity is a trigger.**
  `task_workflow_status` repairs every write of every writer, whatever the switch says:
  an own status that is not a live, non-default status of the task's category in the workflow of its topic becomes
  NULL, and the resolution goes when the task is not completed (invariants 6 and 10).
- **The switch.**
  While `work_management` is off the routes do not exist, the fields `status_id` and `resolution_id`
  and the two event kinds are refused, the row carries no new field, and a status code is written without a
  transition check, exactly as before (invariant 11).
  Stored workflows stay valid; the trigger keeps every row valid.
- **Refusals without a new error code.**
  A refused move is `409 conflict` with `detail.reason` `transition` or
  `condition` (and `detail.conditions`), so an older client and an older agent tool meet a code they know.
- **The condition catalog** is an extension point of the hub (`<area>/transition_conditions.py:CONDITIONS`); WM-02
  registers `assignee_required` and `resolution_required`.
  A condition names the field of the fields route that can
  satisfy it in the same request, which the transitions read answers.
- **Rights** (D-906-2, by its recommendation): org:admin configures, org:member reads; the two event kinds are an
  admin's. **The hub's own status changes** (D-906-10, by its recommendation (a)) pass no transition and no condition.
- **A status that goes: the request moves its share, a job the rest.**
  This section says that the hub "then moves
  every task concerned"; it names neither a job nor a pending state, and this package settles how.
  Moving a task costs
  an audit row and a frame (measured: about 1 ms per task), so one transaction moves at most 2000 tasks.
  The request
  that archives a status or gives a topic another workflow stores who takes over (with the archived status; the
  mapping with the topic), archives the transitions and moves at most 2000 tasks; the hub job `workflows.moves` moves
  the rest in steps of the same size, each its own transaction, from the stored rows - also after a restart, and
  whatever the switch says (invariant 10).
  There is no pending state that refuses anything: until its step a task
  names the status that went, which takes no new task and is answered with the workflow's archived statuses; its
  category is unchanged, so the row is valid at every moment.
  The answer names no task and no number (invariant 2).
- **The invariant of a move that waits.**
  At every moment each task that holds a gone status - an archived one, or
  one of a workflow its topic no longer uses - has exactly one final status, given by the stored configuration
  alone and the same as a move of every change in one go would give, whatever order requests and steps of the job
  take (`agent_hub.workflows.store.final_status`): an archived status of the topic's workflow goes to its stored
  successor (`move_to`), a status of another workflow to what the topic's `mapping` names for it, null and anything
  else to the default status of the task's category.
  One step answers, because the writes keep every `move_to` and
  every value of a `mapping` a live status or null: a status that goes takes over, in the same transaction, every
  successor and every mapping value of a topic of its workflow that named it; a topic's new `mapping` is carried
  forward for every status its tasks still hold, through their final status under the old configuration; the
  request's own move of an archive takes only the tasks of topics that use the workflow.
  Every move - the
  request's, the job's (which took the organization's lock of the configuration, the first lock of every
  configuration write, and after it only task rows, no workflow or topic row; since the amendment below it holds its
  topic's configuration rows instead) - moves a task to its final status, and
  a status change and the answer of the moves a task may take start from it.
  Such a move tells no watcher, on
  purpose: it is no change a person made to the task; the notification of WM-16a is called only by the write of a
  task's fields (`agent_hub.tasks.fields.put_fields`), which neither move goes through, and it stays so when
  `notify_kind` goes onto `status_id`.
  Two changes have no clean rule while tasks wait, and
  are refused with `409 conflict`, `detail.reason` `moving`, until the job has moved them: taking back the archive of
  a status whose tasks wait (back, they would stay where a move in one go had taken them away), and giving a topic
  back a workflow some of its tasks still wait to leave (their status would read as their own again).
  A seeded
  property test compares random sequences of these changes and of single steps of the job with a model that moves
  at once (`tests/platform/hub/workflows/test_final_status.py`).
- **Amendment of 2026-12-23: the request moves no task** (pull request #2190, under the owner's standing rule: every
  request stays within 100 ms, longer work leaves the request path and its state is answered through the Agent API).
  The request's share of 2,000 tasks took a change of a topic's workflow about 1.3 s and an archive of a status about
  1.5 s at 100,000 tasks of the topic (the violation V-PR2182).
  The repair brings both requests to the figures of hub-call inventory [M-PR2190](../hub-call-inventory/M-PR2190.md);
  at 100,000 tasks on the work VM of one core the cells named in point 6 still went over 100 ms through commits that
  waited for the disk.
  By REVIEW.md that stays open until a volume-gate run on the CI's hardware, which a person starts, measures them
  within the bound; the pull request is not merged as the repair before that.
  The steps of 5 tasks (kept against steps of 1 by the measurement of point 6), the count capped at 100 and the
  violations recorded until that run are the coordinator's decisions under the standing rule, not decisions of the
  owner.
  1. **The request records, the job moves.**
     Both requests store where the tasks go as before (`move_to`, the topic's `mapping`) and record, in their own
     transaction, one running move per topic concerned (`hub.topic_move`, migration `20261223205700_topic_move`): the
     statuses whose tasks of the topic are still to move.
     An archive records it for every topic that uses the workflow and has a task in a status it archives; a change of a
     topic's workflow for every live status of its old workflow its tasks hold and every status of the topic's move
     (`moves.held_of`: one probe of the index `task_topic_status` by organization, topic and status per status,
     migration `20261223205701_task_topic_status`, built concurrently), never a skip scan over the topic's tasks, which
     steps over the dead entries a move leaves and which a request cannot bound; a change back to a workflow a status of
     the topic's move belongs to is refused `409 moving` while a task of the topic still holds it.
     The stored mapping also keeps the successor of every status the old mapping names and every archived status of the
     old workflow: a status no move names yet (point 2) so ends where a move in one go had taken it once the
     reconciliation recorded its move.
     Going back to the workflow such an unnamed status belongs to is taken, and its
     tasks keep the status, live again: the limit of the rollout, as for every write of the previous code the
     reconciliation has not looked at.
     Taking an archive back probes only the topics whose move names the status.
     The index entries of the tasks a move took away stay until the table is vacuumed; the job's read ahead of each step
     reads those of the tasks the step before moved (`moves.warm`, from the move's `swept` to its cursor), so the index
     marks them dead and no probe reads their rows again: a probe that had to read 100,000 of them first took 402.0 to
     420.3 ms with a cold cache, 60.0 ms when every step's tasks were read so (inventory M-PR2190).
     A move the previous hub code made during the rollout is not read so: the first probe of its topic can take that long
     once with a cold cache, until the table is vacuumed.
     A status that is live for a topic again (it goes back to the workflow, an archive is taken back) leaves the move's
     list with a cursor on it and its skipped tasks (`moves.forget_live`), so no probe skips a task a person gives it
     and the read counts none of them as pending.
     The job `workflows.moves` (`agent_hub.workflows.moves`) takes the due move, its topic's row of
     `hub.topic_workflow` and the row of the workflow it uses `FOR SHARE NOWAIT` - the rows every change of where the
     topic's tasks go holds `FOR UPDATE`, never the organization's lock of the configuration, so no configuration
     request of another topic or workflow waits for these rows, and a row a change holds gives the move back at once;
     a change of the moving topic or of its workflow takes them under the organization's lock and waits for the step's
     commit, and every later configuration change of the organization waits behind it (measured in inventory
     M-PR2190: such a change beside the running job 11.3 to 13.5 ms in the median and at most 18.8 ms, against 6.0 ms
     with the job not running; a step holds the rows 2.0 to 2.2 ms in the median, and as long as its commit waits for
     the disk) -, the
     move's row, then at most 5 tasks of its first status above the move's cursor (the highest task ID
     it moved of that status, so no step and no read walks the index entries of the tasks moved before), moves them to
     their final status with one append of their audit rows, commits, then reads their frames outside every lock, and
     pauses; a status without a task leaves the list, an empty list ends the move `done`.
     Before its transaction a step reads, without a lock, the pages its update and append will touch (the next tasks'
     rows, the places of their audit rows in the audit's indexes by task, and the leaves of the index of the hash where
     the rows it will append go if no other row comes first, built from the same reads and the same time,
     `moves.warm` and `audit.chain.touch`), so the time it holds its topic's configuration rows, the task rows and the
     audit lock is not spent reading the disk.
     Since [ADR-3022](3022-what-the-hub-stops-keeping.md) the hash of an audit row has no index, so the step reads no leaves of it any more (`audit.chain.touch` is gone).
     The audit append stays in the step's transaction, as its last statement: only so every moved task has exactly one
     audit row after a crash and its row comes in the chain before the row of a later change of the task (a person's
     change waits for the task's row lock until the step commits); an append in a later transaction would need a record
     of the rows still to append and would let such a change commit its row first, and a change of the topic's
     configuration that committed before the step's tasks are visible to it would miss them in its probes (a row lock
     lasts to the commit, so the configuration rows cannot go before the append).
     From its append to its commit a step holds the global audit lock, as every audited write of the hub holds it from
     its append to its commit (`agent_hub.audit.chain`): meanwhile every audited write of any organization, the refusal
     of a change included, waits for it, also while the commit waits for the disk's flush of the write-ahead log.
     That exposure is the audit chain's, shared by every audited write; this job cannot remove it alone.
     Removing it needs a decision at the level of the chain (where the audit lock is released: not at the commit of the
     writing transaction) and the owner's pending decision on commits and the disk flush (ADR-063 section 3).
     The global scan of the job before (every task of every topic in one pass) is gone: the job reads the recorded
     moves and, a few topics per pass, the distinct statuses each topic's tasks hold (below).
     The job's reconciliation keeps what develop's scan gave for free (invariant 6): it goes round every topic of every
     organization for good, 20 per pass (`moves.reconcile`, `SCAN_TOPICS`), reads the statuses each topic's tasks hold
     outside every lock, one probe per status of the organization that is no live one of the topic's workflow, each its
     own statement (`moves.held`: a skip scan would read the dead index entries of every status the tasks left in one
     statement, which ADR-1191 does not allow beyond 100 ms), and records, in a transaction of its own that holds the
     topic's configuration rows `FOR SHARE` as a step does and waits at most 50 ms for a lock, the move of every one of
     them the tasks still hold that is no live status of its workflow and that no running or failed move names - so it
     decides by the configuration as committed, and no write of it commits beside the record; its place is kept in
     `hub.topic_move_scan` and moves on only past a topic it looked at, so a failed pass or a restart loses no topic,
     and after the last topic it starts again.
     So the job finds a change the previous hub code makes during a rolling deploy (it writes no move), a task written
     under the previous trigger that committed after the backfill of `20261223205700_topic_move`, and tasks the
     previous code moved back into a status below a move's cursor, which the move passed and which the next round
     records again.
     The round notes when it began (by the database's clock, no later than the oldest open transaction of the hub) and,
     once it went over every topic, keeps that time as the last settled round (`hub.topic_move_scan.settled_at`): a move
     whose statuses were last added before it is `reconciled` in the move's read (the tool's outcome is `reconciling`
     until then), and an archive of the previous code - which the trigger `workflow_status_archive_noted` notes, because
     it records no move - is taken back only after such a round (`409 moving` before; the round records the move of its
     tasks, which the take-back then waits for like any other).
     A topic whose pass fails three times in a row (`moves.FAILURES_MAX`, a defect of its data) is passed over by the
     next pass, which logs its IDs and goes on, so one topic never stops the round for every other; a round that passed
     over a topic does not settle, and the next round looks at the topic again.
     No trigger records the previous code's changes: the round finds them, and a change of the topic keeps their
     successors in its stored mapping, so a trigger would only shorten the time until the job finds them (the tests of
     `test_topic_move_reconcile` show each such change finished by the round with the end state the triggers gave).
  2. **What readers see.**
     A task holds a status its topic's workflow does not have as a live one while a move of its topic that names that
     status runs or failed - the request writes the move in the transaction of the change, and the trigger
     `task_workflow_status` keeps every other write valid; the property test checks it after every operation - or,
     after a write of the previous hub code or of a task under the previous trigger, until the job's round records its
     move (point 1); meanwhile it reads and moves from its final status like every waiting task.
     A write that gives a task a status it keeps - an insert, another topic, another status: the follow job of a
     parent's sub-tasks, a change of fields, an import, the previous code - holds the row of that status's workflow
     `FOR SHARE` in that trigger until its commit, as a status change does; every change of where the topic's tasks go
     takes it `FOR UPDATE`, so the change waits for the task's commit and records its status, or the task's write
     waits and finds its status no live one any more.
     Without it a task that came in uncommitted kept a status no move named until the job's round came to its topic.
     The task's category never changes, its moves and its board column start from its final status as before, and the
     topic's read says that the move runs (`move_state` of `GET /v1/orgs/{org}/topics/{topic}/work`); the move's own
     read (`GET /v1/orgs/{org}/topics/{topic}/workflow/move`, `org:member`) answers its state, its times, its failed
     steps in a row, its reason and the tasks moved and still to move (counted up to 100, `pending_more` beyond,
     because every task counted is one index entry and one row).
     Both answer the move only to an admin of the organization, and null to every other member, as for a topic that
     never had a move (invariant 2: a move exists only when a change left a task to move, so its existence, its state
     and its times tell of the topic's tasks as much as a count).
     An admin alone changes a workflow or retries a move (`org:admin`) and reads every workgroup (ADR-058), so the
     check is one statement and tells of no task the admin cannot read.
     It is a plain read without a lock, which never waits for the job; `move_state` of the topic's read carries no
     figure.
     A step of the job commits as every commit of the hub, waiting for the disk flush: whether a commit may skip it is
     the owner's decision still open for the read log (ADR-063 section 3), which this job does not take ahead of it.
     The job is fair: a pass goes in rounds of one step of every due move, and a step that moved tasks puts its move
     behind the others, so a small move of another organization is not held behind a large one.
     After it took its topic's configuration rows a step waits for no task's row: a task another transaction holds is
     passed over (`SKIP LOCKED`) and remembered below the cursor (`skipped`, at most 100; with the list full the tasks
     are taken `NOWAIT`), the other tasks move, and the passed-over ones are taken by their keys once no task is left
     above the cursor, at most 5 per step as every step's tasks, the others and those still held kept for the
     next step, so a person's long transaction on one task never holds a configuration write of the topic for its
     length, and no task is lost - the status stays in the move's list, and the read and the probes count it, until none
     of them holds it; a step that finds nothing but held tasks gives the move back for a second, counting no failure.
     For the move's row and the audit lock it waits at most 50 ms (`lock_timeout`), then the same.
  3. **A second change** while the move runs is taken: it adds its statuses to the one move of the topic under the
     next `generation`, and every step moves by the configuration as it is then, which is where a move of both changes
     in one go ends.
     The two changes that had no clean rule stay refused with `moving`.
  4. **Failures and the retry.**
     Every failed step is rolled back; after five in a row (backoff 1, 2, 4, 8 s) the move ends `failed`
     (`attempts_exhausted`), its tasks where they are.
     A new change or `POST /v1/orgs/{org}/topics/{topic}/workflow/move/retry` (`org:admin`, audit `topic.move_retry`)
     takes it up again under a new generation; a failure counts only against the generation it was a step of.
  5. **Rules and audit** (section 8).
     The job's audit rows are those the request wrote before - `task.fields` with `status_id`, `from_status_id` and
     `cause` `status_archived` or `workflow_change`, under the admin of the change - so no rule runs on them, and a
     status a person or a rule gives a waiting task meanwhile is kept: the task holds a live status then and is no
     task of the move.
  6. **Measured** through the served hub at 5,000 and 100,000 tasks of a topic, every tenth with a session and its rows
     and the audit padded (hub-call inventory [M-PR2190](../hub-call-inventory/M-PR2190.md)): the change, the archive,
     the move's read and its retry (also of a member who reads one of 400 workgroups), configuration requests of the
     moving topic, of another topic and of another workflow beside the running job, a plain audited request and steps
     beside checkpoints, a whole round of the reconciliation over 2,004 topics, and every step of the job (5 tasks)
     with its wait to acquire the audit lock and the time from its acquisition to its commit, against one audited write
     of one row; M-PR2190 names the figures and the cells over 100 ms.
     Every request of the moves stayed within 100 ms there (head 67492c13); every pass of the reconciliation did too
     (at most 37.2 ms), but that was the reconciliation before bd04b560, which read a topic in one statement, and the
     head's read of one status per statement is measured only in one topic's read (302 probes, about 17 ms warm; at
     most 65.6 ms per statement cold), so the volume-gate run measures the round again; 17 of 47,755 steps did not
     stay within 100 ms, the slowest two at 5,329.2 and 5,336.1 ms, `COMMIT`s that waited for the disk
     while the whole work VM stalled on I/O (a read outside every lock and a statement of another job of the hub took
     5,168.4 and 3,155.2 ms in the same seconds).
     A step waited at most 4.8 ms to acquire the audit lock and held it 0.6 to 0.7 ms in the median to its commit, a
     plain audited write of one row 0.4 to 0.5 ms; the audited requests beside the running job waited at most 2.5 ms
     for it.
     A write of another workflow beside the job took 154.1 ms once (its own cold reads, an audit lock wait of 2.5 ms),
     and beside checkpoints a plain audited request of a workflow no move concerns took 147.1 ms (its own `COMMIT`).
     Steps of 1 task do not avoid it: in the same scene they had 16 steps and 15 holds over 100 ms against 12 and 2
     with steps of 5, their longest hold 671.3 ms against 1,075.0 ms in that run (a stall of the disk), and the job took
     4.3 to 4.6 times as long (the change's move 2,674.5 s against 615.7 s, the archive's 5,387.4 s against
     1,161.8 s, with the job's pauses), so the steps stay at 5 tasks.
     That is open (priority 1): the archive, the change and the move's read are violations
     ([V-PR2190](../hub-call-inventory/V-PR2190.md), [V-PR2190-b](../hub-call-inventory/V-PR2190-b.md),
     [V-PR2190-c](../hub-call-inventory/M-PR4525.md)) until a volume-gate run a person starts on the CI's hardware
     measures them within the bound (REVIEW.md).
- **A whole workflow is sent back as it was read:** a status that stays archived may name its stored successor
  again; another successor is refused, because its tasks have theirs already.
- **Bounds:** 50 live and 200 stored workflows and 20 live and 100 stored resolutions per organization, 30 live and
  100 stored statuses and 200 live and 400 stored transitions per workflow, 8 conditions per transition.
  The largest
  `workflow.profile` - a name, 100 status names and 400 transition names of 60 characters - stays below the event
  size limit (invariant 9); its contract fixture `largest` is that body.
- **Not built here, with the row of the package list that owns it:** the workflow editor and the resolutions page
  (WM-19), the status control of the task page (WM-08), the lozenge (WM-06), table columns, groups, history entries
  and import columns of the new fields (WM-25), a board's and a rule's own handling of a status that goes (WM-05,
  WM-14, which extend the path this package owns).
- **The query fields of the three columns** (section 6; section 3 of the package list: WM-02 depends on WM-10),
  entered at WM-10's three places - the hub's registry `agent_hub/workflows/query_fields.py`, the shared list
  `contracts/query/fields.json` and the tables of `agent_platform.queryplan` - with their shared vectors:
  `workflow_status` (`task.status_id`, an ID; grouped by), `resolution` (`task.resolution_id`, an ID; grouped by)
  and `status_changed` (`task.status_at`, a time; the list is ordered by it).
  The language's own field `status`
  stays the category, as WM-10 built it; the field names follow WM-10's writing of a field (lower case and
  underscores, `github_org`).
  The rows carry all three, so a client evaluates them as the hub does.
  Each is the
  column as it is stored, because the rows carry it so: `workflow_status` is empty while a task stands in the
  default status of its category - its one stored form - so such a task is asked by its category
  (`status = todo AND workflow_status IS EMPTY`), and `resolution` is empty on a completed task with the built-in
  resolution.
  A client resolves the name of a status through the newest `workflow.profile` of each live workflow
  and only for a status that is no default status (the name of a default status names nothing: `value_unknown`),
  the name of a resolution through `resolution.profile`, and reads those names only for a query that names a value
  of the field (`agent_platform.tasksearch.names_of`).
- **Names the reader cannot open** are locked, never empty or older (section 6): the agent tool answers
  `names_locked` with every workflow, resolution and move it names, and does not write a new version of a workflow
  over names it cannot open; a profile that does not fit its contract is no profile.
- **Commands of the agent tool:** `workflow list|show|save|archive|unarchive`, `resolution
  list|save|archive|unarchive`, `topic workflow`, `topic work`, `task transitions`, `task move`
  (`agent_platform.workflows`).

**A topic's identity** (amendment by the repair of pull request 2332).
A topic ref is unique only within its organization.
The browser creates a topic's ref, and a member of another organization may write a `topic.profile` with the same ref in their own organization, for example after seeing it in a shared link, a screenshot or a former membership.
So everything the hub holds about a topic is keyed by its organization and its ref, and every read and write names both.
That holds for the workflow a topic uses and its mapping (`hub.topic_workflow`, keyed by `(org_id, topic_id)`) and for the types it offers (`hub.topic_type`, once per organization, topic and type).
It holds for its keys: `hub.topic_key_counter` by `(org_id, topic_id)`, `hub.task_key` by `(org_id, topic_id, number)`, and the trigger `task_key_assign` numbers a task from its own organization's counter only.
It holds for its boards (`hub.board`, read by organization and topic) and for a board's status key (`hub.board_status_key` reads the row of the status's organization).
It holds for the status a task may hold: the trigger `task_workflow_status` and `agent_hub.workflows.status.place` read the workflow of the task's topic in the task's own organization.
The hub does not refuse a ref because another organization uses it: such a refusal would tell one organization that another uses that ref (invariant 2).
A change of a topic's workflow is answered the same whether or not another organization's topic has the same ref.
Migration `20261223193552_topic_per_org` keys the four tables `hub.topic_workflow`, `hub.topic_type`, `hub.topic_key_counter` and `hub.task_key` so in one cut, and it changes, moves and deletes no row.
Before a key changes, it counts the rows that more than one organization shares under the old keys.
A row is shared when its ref holds rows of more than one organization in those four tables, when a row of `hub.topic_workflow` names a workflow or a status of another organization, or when a row of `hub.topic_type` names an own type of another organization.
A task or a live row of `hub.board_column_status` that holds a status of another organization's workflow counts as shared as well.
If the migration finds one, it fails with each such table and its count (`failed migrate: <message>`), and its transaction changes nothing.
A person then decides about those rows, instead of the migration losing them or giving them to one organization.
A later table or statement that holds something per topic keys it by organization and topic as well.

*The exception to invariant 6 for this cut.*
Invariant 6 does not hold for the four tables `hub.topic_workflow`, `hub.topic_type`, `hub.topic_key_counter` and `hub.task_key` during the one transition to the keys by organization and topic of migration `20261223193552_topic_per_org`.
It holds for every other table and every other transition, and for these four tables again after this one.
During the rollout of that migration and after a rollback to the hub release before it, the writes of the release before to these tables are not kept valid.
Its upsert of a topic's workflow `ON CONFLICT (topic_id)` fails, since no key by `topic_id` alone exists any more.
Its reads and writes of these tables by the ref alone may reach another organization's rows of the same ref.
Why: to keep those writes valid, `hub.topic_workflow` would have to keep its key by `topic_id` alone, so a ref would have one row there.
Then the hub would have to refuse one organization's topic its workflow because another organization's topic holds the ref, which tells it that the other uses that ref (invariant 2).
Guards of the database could repair only part of the release before's writes, since a row does not tell which organization such a write came from.
What bounds it: the routes of the release before that write or read these tables are those of the feature `work_management` (its switch in `src/agent_hub/features.json`), so where that switch is off when this release arrives, nobody reaches them during the rollout or after a rollback.
The trigger functions the migration replaces serve every writer of `hub.task`, the release before included, so a task takes a status and a key of its own organization only.

### 2. Issue types, hierarchy and keys

**Decision.**

- **Types.**
  A task has an issue type: one of the built-in types Epic, Story, Task, Bug and Sub-task, or an own type
  of the organization.
  Every type has one of three levels – epic, standard, sub-task – and an icon: one code of a
  closed list of icon codes.
  The list is part of the hub's codes, set with the built-in types' codes by the package of
  this section, and the hub refuses any other code; how a code is drawn is section 10.
  A topic chooses which types it
  offers.
  Every existing task is a Task.
- **Hierarchy in three levels.**
  A task may have a parent exactly one level above it: an epic holds standard tasks,
  a standard task holds sub-tasks, a sub-task always has a parent, an epic has none.
  **A tree lives in one
  workgroup** (section 12; open decision D-906-8).
  An epic may hold tasks of other topics; a sub-task always has its
  parent's topic.
- **Children, progress and the epic of a task** are answered by the hub: the children of a task are a filter of the
  existing task list, their progress is a hub figure, and the epic of a task is derived from its parents when it is
  answered, so it is stored nowhere and cannot fall out of step.
  An epic has a colour from the label colours of
  ADR-455, shown on its children's cards.
- **Keys per topic: a sealed prefix and a hub number.**
  The key of a task is `<prefix>-<number>`.
  The number is the
  hub's, counted per topic from the moment the keys of the topic are started (configuration, D-906-2); it is never
  reused and never given to another task.
  A task moved to another topic gets a key there, and **its former key keeps
  resolving to it for good**.
  The prefix abbreviates a sealed topic name and is therefore sealed itself; it has the form
  the `key` of the grammar of section 6 names, which the client that seals it checks; a renamed
  prefix keeps its former prefixes, so old keys in old texts still resolve.
  A task without a key shows its handle
  `#<number>` as today.
- **Keys everywhere.**
  Both clients show the key wherever a task is named and accept a key wherever a task is
  named; in a sealed text the reader's client turns a key into a link and the text stays unchanged.
  The web client
  has no one place that names a task today – the title and `#<number>` are rendered where they are needed –, so one
  shared part names a task, its key before its title and as a link, and replaces every such rendering; the agent
  tool answers the key beside the handle in every object it answers for a task.
  What a reader without the
  organization key sees instead of a key is invariant 16.
- **Existing key lists.**
  A topic that already numbers its tasks with a unique text field (ADR-455 §2, for example
  `SEC-012`) can adopt those numbers once, when its keys are started; the text field itself stays what it is.

**Where each datum lives.**

| Datum | Where | In clear for |
|---|---|---|
| a task's type, parent and epic colour; own types with level, icon code and colour name; the types a topic offers | hub tables | the hub (IDs and codes) |
| every key number a task ever had, with its topic | hub table | the hub |
| the name of an own type; the key prefix of a topic and its former prefixes | sealed events of the organization | members of the organization |

**Compatible.**
A task without a type is a Task, without a parent a root, in a topic without keys it shows
`#<number>`.
An older client and a previous hub release never write a type or a parent; where such a writer moves a
task to another topic, the hub itself keeps what follows a topic valid (status, key, the topic of sub-tasks).

**Archived, not deleted.**
An own type is archived and stays on the tasks that hold it; a type a topic no longer
offers is hidden there, not removed; a key is ended, never deleted.

**Rejected.**
*A plaintext prefix at the hub:* a word people chose for a topic whose name is sealed.
*The key as
the unique custom field of ADR-455:* checked by clients only, not race-free, no counter.
*A key per organization:*
that is the existing `#<number>`.
*A free hierarchy of any depth:* cycles and unbounded trees; three levels are what
the order names.
*Trees across workgroups:* D-906-8.

Settled by the package WM-03 in its own pull request, the hub's resolution of a key and the agent tool's acceptance of
a key included (the shared part that names a task and the key link in sealed texts by WM-06, the key in the link form
of the task page by WM-08, the pages by WM-08, WM-18 and WM-19): routes and their fields, rights per route, audit and
read actions, contracts, database tables and indexes, bounds, pages and their routes, commands and options, tests.

**Built by WM-03** (amendment of this section; the contract is 03-api.md §4.6.9, the tables 02-data-model.md §2.4.7,
the contract changes `contracts/changes/WM-03.md`).

- **Types.**
  A task's type is `task.issue_type`: `epic`, `story`, `task` (the column's default, so every existing task
  is a Task without a rewrite of its row), `bug`, `subtask`, or `custom` with `task.type_id` naming an own type
  (`hub.issue_type`: level, icon code, colour name).
  The closed list of icon codes is
  `agent_hub.workitems.codes.ICONS` (16 codes, the five built-in types' own among them), checked by the migration and
  by the route; the colour names are the eight of the labels.
  An own type's level is set once.
  A topic's offer is
  `hub.topic_type`, a full list written whole; a type is hidden, never removed.
  Its version (`hub.topic_type_list`, counted by a trigger once per transaction that changed the list) is named by a
  write that read it (`expected_version`), and another stored one is `409 version_conflict` (hub follow-up of WM-03).
  The version is kept per organization and topic (key `org_id`, `topic_id`), as a ref is unique only within its
  organization: a write in one organization never counts or compares another organization's version of the same ref.
  The version ends at 2147483647 (the table's check): a write that would change a list there is `409 conflict`
  `version_exhausted`, nothing audited or written, and the trigger keeps a write of the previous hub code at it.
  A type a task does not hold yet must be
  offered by its topic; a type it holds stays.
  A list whose every offered entry is an own type archived since offers
  like no list (the five built-in types and the live own types): archiving a type never leaves a topic offering
  nothing, and archiving needs no check of the topics.
- **Hierarchy.**
  `task.parent_id`, judged with the type of one request together (`agent_hub.workitems.task_fields.settle`,
  through the new hook `TASK_SETTLE` of the fields route, beside its `TASK_AFTER`): a parent of the task's own workgroup
  exactly one level above; a sub-task always has a parent and its parent's topic; an epic has none; a task with
  children keeps its level.
  Refusals use existing codes: `400 request_invalid` at the field, `409 conflict` with
  `detail.reason` `hierarchy`, `413 quota_exceeded` (scope `task`) beyond 500 children per parent.
  Because the levels
  are strictly ordered, a tree has at most three levels and no cycle.
  The trigger `task_tree` guards the same for every
  writer and repairs what follows: a sub-task stays on its parent's topic and a colour stays only on an epic; the
  moved task's own row names its `key_number` too (the hook `TASK_DETAIL` of the fields route) and the own `status_id`
  the move kept, with `status_kept` (no status change of a rule, section 8), so every stored change a request makes is in an audit row that names it (invariant 5) and the audit
  alone tells the status after a move (the reports' projection, section 7).
  The sub-tasks of a task moved to another topic follow it after the request (inventory V39, owner decision of
  2026-12-22: every request stays within 100 ms, longer work moves out of the request path and its status is exposed
  through the Agent API).
  The fields route moves the task, records the follow in the same transaction (`hub.task_follow`, one row per parent,
  migration `20261222125420_task_follow`) and answers; a topic whose key numbers do not suffice for the task and its
  sub-tasks still refuses the move (`409 conflict`, `keys_exhausted`).
  The job `workitems.follow` (`agent_hub.workitems.follow`) then gives them the parent's topic in steps of at most 10,
  each in the lock order below, and audits each as the route did before (`task.fields`, `cause` `parent_moved`, with
  every value the move changed on it: the topic, `status`, `status_id` and `resolution_id` of the new topic's
  workflow, `key_number`, `sprint_id`; and an own `status_id` the move kept, unchanged, with `status_kept`) and sends
  its frame.
  Until a sub-task's step ran, readers see it in its old topic; `GET /v1/tasks/{task}/follow` says `running`, `done`
  or `failed` with the counts of the parent's sub-tasks, which are tasks of the parent's workgroup (invariant 2).
  A transient failure of a step is taken again after a pause, at most five times in a row (a step that moves
  sub-tasks starts the count again), then the follow ends `failed` (`attempts_exhausted`); key numbers another task took meanwhile end it `failed` (`keys_exhausted`); the sub-tasks
  left stay in their topic, and the next move of the parent starts a new follow (`done` in that request when every
  sub-task has the new topic already).
  A failed follow can also be taken up again without a move (owner decision: "A retry command of its own for a failed
  follow job: yes, as a small separate pull request"): `POST /v1/tasks/{task}/follow/retry`, with the right of a move
  of the task, gives it a new generation, its failed steps 0, no reason and no end, due at once, and the person who
  retried as its requester (a rule's follow loses its rule and run), all in one statement on its row under
  `TREE_LOCK`; with no sub-task left off the parent's topic and no frames owed it ends `done` in that request.
  A follow that runs or is done is refused (`409 conflict`, `follow_not_failed`); the request moves no sub-task, and
  its audit row `task.follow_retry` names who retried, the reason the follow had failed with and its requester before
  (`from_kind` `user` or `hub`, and for a rule's follow its `rule_id` and `run_id`, so the rule stays traceable when
  the hub acted for it); the failed follow stays in the row history (E-66).
  A follow failed `keys_exhausted` may be retried as well, and fails again after its next step until the topic has
  numbers for its sub-tasks; the agent tool's `task subtasks-follow-retry` and "Try again" on the task page send it.
  Each follow has a `generation`, one above the follow it replaces; the job ends a follow and counts its failures
  only while the row still has the generation it read, so a move that commits while the job ends the frames of the
  previous follow is never marked `done` with its sub-tasks off the new topic; the task page and the agent tool never
  hide sub-tasks without the parent's topic behind a state.
  A second move of the parent replaces the follow (the job takes the parent's topic as it is at each step, under
  `TREE_LOCK`), and while a follow runs a write that would change a sub-task's topic - its type or its parent - is
  `409 conflict`, `follow_running`; every other write of a sub-task lands and leaves its topic to the job, so no
  request of a sub-task takes the trees' lock after the sub-task's row while a step moves it.
  A write does what it names: a write of a sub-task that names no field of the hierarchy never changes its topic,
  whatever the state of the follow (none, running, failed, done); bringing a sub-task a failed follow left behind to
  its parent's topic is the next move of the parent, or a write of that sub-task's topic, which takes `TREE_LOCK`
  before its row.
  The follow is the repair of a call of ADR-1191 and runs whatever the feature switch says (ADR-1191 section 6); only
  its read and retry routes, the agent tool's `task subtasks-follow` and `task subtasks-follow-retry` and the line of
  the task page belong to the feature.
  A writer that does not name the task in the setting `hub.subtask_follow` - the previous hub code, a session of the
  owner - still moves the sub-tasks in its update through the trigger `task_subtask_topic`.
  A move under another epic changes the epic every sub-task derives when its row is read: the request records that
  their frames are owed (`frames` of the follow), and the job sends them in chunks of 50 once nothing is left to move,
  without a lock of the trees - 500 frames read and sent in the request took 3 of 1,003 requests over 100 ms on a work
  VM (V39); the job pauses 10 ms after each step and chunk, since it runs in the hub's process beside the requests.
  A status and a sprint stay in the request: they hold 100 ms at 500 sub-tasks (V39).
  The epic of a task is derived when its row is read and stored nowhere.
  Invariant 3
  needs no exception.
- **Concurrent writes.**
  One lock order for every writer, written once in `agent_hub.workitems.store.LOCK_ORDER` and
  cited by the routes, the triggers and the migration: (1) the workgroup's lock of its trees (`TREE_LOCK`; a tree lives
  in one workgroup), (2) the organization's lock of its keys (`KEY_LOCK`), (3) the base's order of
  `agent_hub.events.store.append_events` (organization rows, the creation lock of a task, the global audit lock (4),
  `scope_head` rows), (4) the global audit lock, then the rows of tasks: no writer waits for it while it holds a
  `scope_head` row or a task's row (amended by #3075; it stood last before).
  The trigger `task_tree` takes (1) for every change of a parent,
  a level or a topic, the trigger `task_key_assign` (2) for every insert with a topic and every topic change - for every
  writer.
  The paths of this release take them first, so the triggers find them held: the fields route, once it
  checked that the task exists and that the caller may write it (without a lock, so a caller without the right takes no
  lock of a foreign workgroup or organization; checked again under the row lock), before the task's row
  (`lock_fields`) - (1) only for a request that names `parent_id`, `issue_type`, `type_id`, `topic_id` or
  `color` (the columns of `task_tree`), (2) only for one that names `topic_id` or `parent_id` (a sub-task follows its
  parent's topic); the create of a task with a topic (2) before `append_events` (`lock_create`; no insert names a
  parent, WM-18); a start of keys (2) before its reads and its audit row.
  A captured task of a person request has
  neither topic nor parent and takes neither; the writes of types and offers take only the configuration lock and the
  audit lock.
  A write of other fields (status, urgency, assignee, resolution) takes neither lock and waits for no tree.
  So the route's checks (levels, children, the bound of children, the parent's topic) and the trigger read what every
  earlier change committed, two concurrent changes cannot together build a cycle, a fourth level, a story under a story
  or a sub-task on another topic than its parent, and no two writers of this release wait for each other in a circle.
  A deadlock or a serialization failure - possible only beside the previous hub code during a rollout or after a
  rollback, which takes the triggers' locks after its audit row or its task's row - and a refusal of the trigger after
  the route's checks are answered `409 conflict`, `hierarchy` (`agent_hub.workitems.store.concurrent`), by the fields
  route, the create with a topic and the start of keys.
  What serializes, in both switch states: the hierarchy requests
  of one workgroup among themselves; requests naming `topic_id` or `parent_id`, creates with a topic and starts of keys
  of one organization among themselves (switched off only `topic_id` exists of these).
  The tests make each race
  deterministic: the first writer holds a lock in an open transaction, the second - a statement on another connection,
  or a request of a route - is started and seen waiting before the first commits
  (`tests/platform/hub/workitems/test_concurrency.py`: a cycle, a fourth level in both orders, a story under a story, a
  sub-task's topic, the bound of children, a start of keys against a move and against a create, a move against a create
  with a topic in both switch states, a plain write beside a held tree lock, the order of the locks of each path, and
  the answer to a deadlock and to the trigger's refusal).
- **Switched off,** the integrity of a tree stays on (invariant 10): the route refuses to move a sub-task made while
  the feature was on to another topic (`409`, `hierarchy`), as it does while on, instead of answering and auditing a
  move the trigger would not store (invariant 5); a parent's move takes its sub-tasks along and audits each as stored.
- **Watchers** (section 9, WM-16a's rule that the field registry says which changes notify): `issue_type`,
  `type_id`, `parent_id` and `color` are `notifies` without a `notify_kind`, so a change of any of them tells the
  watchers `task.changed`, once per request.
  What the triggers change on other tasks (a sub-task following its parent's
  topic, a sub-task's epic) tells nobody, as the moves of a status that goes tell nobody (section 1)
  (`tests/platform/hub/watchers/test_workitems_fields.py`).
- **Children and the epic.**
  `task_reader.children {total, todo, inProgress, completed}` is the hub's count, one
  statement per page; the children are the task list with the query `parent = <task>`.
  `task_row.epic_id` is derived
  when the row is read and stored nowhere; a story's move sends the frames of its sub-tasks.
- **Keys.**
  `hub.topic_key_counter` exists from the start of a topic's keys (`POST …/topics/{topic}/keys/start`,
  admins, once; the adoption names the tasks of an existing list with their numbers, at most 2000 per start, then
  every other task of the topic is numbered by creation from the highest named number on); `hub.task_key` holds every
  number a task was given.
  The trigger `task_key_assign` numbers every task that enters a topic with keys, whoever
  writes it and whatever the switch says, and ends the key of a task that leaves, which keeps resolving to it
  (`GET …/topics/{topic}/keys/{number}`, for a reader of the task, else `404`).
  A start and an insert or a move are
  serialized by the organization's advisory lock of its keys, so no task of a started topic is left without a key; a
  test runs a start, route moves and moves of the previous code in threads at once and checks that every task of the
  topic ends with exactly one open key and no number twice (it races them, it does not force an order; the order of
  the locks is the one of "Concurrent writes").
  The answer of a start names no last number.
  A key is written as the
  grammar of section 6 writes it: leading zeros of the number are taken (`SEC-012` names 12).
- **The highest key number** is 999999999 (`agent_hub.workitems.store.KEY_NUMBER_MAX`), one value for every writer:
  the CHECKs of `hub.task_key.number` and `hub.topic_key_counter.last`, the trigger `task_key_assign`, the route's path
  and body, the contract `task_key_number` and the agent tool (a test compares them).
  Nine digits, because a key is
  read and typed by people and every adopted number list of a tracker fits far below it, and within a 32-bit integer,
  so every client and the database agree; the base's `2^53 - 1` of IDs and counters would let a start that adopts a
  number near it push the next numbers beyond what any reader takes, and a start happens once and numbers are never
  reused.
  A start whose numbers would pass it (the highest named number plus the topic's other tasks) is refused
  (`409 conflict`, `keys_exhausted`) and writes nothing; a task that would enter a topic whose counter reached it is
  refused by the trigger (constraint `task_key_exhausted`, answered `409 conflict`, `keys_exhausted` by the fields
  route and the create with a topic) - never numbered beyond it, never left without a key.
  A number in a path is judged
  by its length before it is converted, so no text of any length answers anything but `404`; the start's audit row
  names `adopted` and `numbered`, every key it gave.
- **What the hub holds about a key** is the topic and the number; the prefix is the sealed `topic.key` `{key,
  former_keys}` (the key of the grammar of section 6, at most ten letters or digits, at most ten former prefixes - a
  rename beyond that drops the oldest, whose keys in old texts then resolve no more), whose form and uniqueness in the
  organization the agent tool checks before it seals (`agent_platform.taskkeys`).
  The tool resolves a key through the
  topic that holds its prefix now before one that held it before; two topics that hold it alike (two current, or no
  current and two former) are `invalid_argument`, `key_ambiguous`, naming both, never a guess.
- **The query.**
  Fields `type`, `own_type`, `parent`, `epic` and `key` (the number of the current key; a key written
  for `key` names its task) and the list function `childrenOf(task)`; the condition `children_done` joins the catalog
  of section 1.
- **The agent tool.**
  Commands `type list|save|archive|unarchive`, `topic types`, `topic key`, `topic keys-start`
  (`--adopt <field>` reads the field's values in the workgroups the caller reads, answers a dry run unless `--apply`,
  always with the notice of the tasks it cannot read), `task hierarchy`, `task children`, `task key`
  (`agent_platform.issuetypes`).
  Every command takes a key wherever it names a task (`--task` and `--parent` everywhere,
  `--to` of `task link`, also as a repeated option; `agent_platform.taskkeys.accept`, called once in
  `agent_platform.commands.with_account`; a test walks every option of the tool and fails for one that names a task
  and is not taken), and every object the tool answers for a task carries the handle `#<number>` and `key` beside it
  while the hub serves work management (`taskkeys.Keys`, in the modules that form the handle: `tasks`, `attention`,
  `mainagents`, `prwho`, `issuetypes`).
- **Bounds:** 50 live and 100 stored own types per organization; 105 entries per topic's list; 500 children per parent;
  2000 named items per start of keys; ten former prefixes per topic.
- **Not built here, with the package that owns it:** the type icon drawings, the key link and the shared part that
  names a task (WM-06), the type, parent, children and colour on the task page (WM-08), "Create" with type and parent
  (WM-18; the hub's `POST /v1/tasks` is unchanged, a client sets type and parent with the fields route), the
  configuration pages of types and keys (WM-19), the swimlane by epic (WM-05), the sprint unit of a parent and its
  sub-tasks (WM-07), sums over children (WM-16b), the table columns, groups and import of the new fields (WM-25).

### 3. Rank, the status board, swimlanes, WIP limits and board configuration

**Decision.**

- **One rank.**
  Every task has a rank, a position in one order of its organization that a person sets by moving a
  task before or after another.
  The backlog, a sprint, a board column and the children of a task are all sorted by
  it, so they never disagree.
  The hub computes the rank; moving one task changes one task.
- **The status board.**
  A board belongs to a topic; its columns are the statuses of the topic's workflow, one or
  several per column.
  The hub computes the board: the columns with their cards, counts and limits.
  Dropping a card on
  another column is one status change through the hub with the checks of section 1, together with its new rank; a
  column no transition leads to takes no drop, and what a card shows between the drop and the hub's answer, and after
  a refusal, is the rule of drag and drop in section 10.
  A card shows key, title, type icon, priority, assignee,
  labels and the epic badge.
- **A topic has a board without configuration:** a default board computed from its workflow.
  Configured boards are
  stored; a topic may have several.
- **Swimlanes** group the cards by assignee, by epic, by priority, or not at all; the hub answers the lanes.
- **WIP limits warn, they do not refuse.**
  A column over its limit is only marked; refusing belongs to a workflow
  condition, not to one board of several.
  The count behind the mark is the hub's over all tasks of the column; the
  mark shows no number of unreadable tasks beyond the column's count (invariant 2, the exception of a bound).
- **Board configuration** holds the mode (Scrum or Kanban, section 4), the columns with their statuses and limits,
  the swimlane and quick filters, which are queries of section 6.
  The unit a board counts in is section 4's.
- **The situation board stays its own view:** that is the order's name for the existing board, the third mode of the
  task overview (ADR-108; its columns are named in the Context), with its code in saved views.
  Its label changes when
  the status board exists, so that "Board" names one thing.

**Where each datum lives.**

| Datum | Where | In clear for |
|---|---|---|
| a task's rank | the task's row at the hub | the hub |
| a board: topic, mode, swimlane code, columns, their statuses and limits | hub tables | the hub (IDs, codes, numbers) |
| the names of a board and its columns; the quick filters with their query texts | sealed events of the organization | members of the organization |

**Compatible.**
Every existing task gets a rank by a migration; the existing orders of the lists stay as they are
and the rank is one more.
An older client never sets a rank; a task a previous hub release creates still gets one.
The third mode of the task overview keeps its code and its function; only its label changes, behind the switch.

**Archived, not deleted.**
Boards and columns are archived.

**Rejected.**
*A numeric position per column:* every move renumbers a column and two movers collide.
*A rank per
board:* backlog, sprint and board would disagree.
*A rank per workgroup:* a board spans the workgroups of its topic
and could not store the order a person sets across them.
*A rank computed by a client:* against E-58.
*WIP limits
that refuse:* a second, hidden workflow rule per board.

Settled by the package WM-05 in its own pull request (the board page by WM-20, its configuration by WM-19, the card
and its drag and drop by WM-06): routes
and their fields, rights per route, audit and read actions, contracts, database tables and indexes, bounds, pages and
their routes, commands and options, tests.

**Built by WM-05** (amendment of this section; the contract is 03-api.md §4.6.12, the tables 02-data-model.md §2.4.9,
the contract changes `contracts/changes/WM-05.md`).

- **The rank** is `task.rank`, a text of base-36 digits compared byte by byte, at most 40 characters and never ending
  in `0`, so a rank between any two always exists (`agent_hub.boards.rank`).
  It is hub-internal, as the table above says (in clear for the hub): no answer, audit detail, frame or cursor names a
  rank, so neither a rank nor the distance between two ranks reaches a reader (invariant 2); a client reads the order -
  a list ordered by rank, a board's cards - and moves by anchor, which is all the order needs (WM-20's drag and drop,
  WM-21's planning, the children by rank).
  It is unique per organization (the
  deferrable constraint `task_rank_unique`).
  The rank of a new task is a head (`hub.rank_head`): ten base-36 digits and `i`, the value being the moment of its
  insert in microseconds since 1970 plus its organization's offset (`rank_offset`, 0 until the clock first falls
  behind); where that does not pass the organization's last head (`rank_last`), the value is one above it and the
  offset rises by the difference, so the heads after it follow the clock again from there.
  The source is the organization's own row `hub.task_counter`, which the trigger `task_rank_assign` reads and writes
  for every writer and whatever the switch says (invariants 6 and 10) - the row of the task counter every insert of a
  task locks already (`task_number`), so a create takes no lock it did not take before.
  The source being the organization's own, no rank depends on another organization's creates.
  When the source stands ahead of the clock (a restore onto a clock that is behind, an explicit head ahead of the
  clock written from outside, a clock stepped back; no route of the hub reaches that state by itself), only the first
  create after such a jump takes the value one above the last head, and every later one follows the clock plus the
  raised offset.
  Inside the hub two heads can still differ by exactly one per create between them - creates that follow each other
  within one microsecond, or a clock that stands still -; that is one reason more why no rank is ever answered.
  The row is exported and restored with the organization; a head written from outside - a restore, a statement with
  an explicit rank - raises the source to it in the same trigger (`hub.rank_value`), so after a restore the next create
  and a move to the end are answered as before and the new task stands last.
  A create that still meets a stored head (a writer that bypassed the trigger) is `409 conflict` (`rank`) and may be
  sent again.
  A rank of another form written from outside above every head (a statement, not a route: a move never takes a rank at
  or above the next head) stays above every later create, as any order a statement writes stands; the hub's routes
  never write one.
  From the last head on (the year 2085 less the offset, also for a stored source at the type's maximum) a create is
  `409 conflict` (`rank`), never a failure.
  The migration gave every existing task the head of its `created_at`, raised to one above the previous one of its
  organization where that is not later, and set each organization's source to its highest head (offset 0).
  The rule of the order beside creates in flight: every head (of any value, whether a task holds it, holds it in a
  transaction not committed yet, or nobody does) is a fixed boundary no move and no spread crosses.
  A moved task takes the midpoint of its gap below the next head above the gap's lower end
  (`agent_hub.boards.rank.limit`); a spread re-ranks only moved tasks strictly between two neighbouring heads.
  So a new task, committed or still in flight, stands after every task that stood before it when it took its value,
  and an older task stands after it only when it was moved behind it or behind a task created later.
  "At the end" means right after the last task the mover sees: a create that commits later sorts after the moved task.
  The gap of a move is the one between the tasks the mover reads, and a person's move appends three digits of the moved
  task's own ID to the midpoint (`agent_hub.boards.ranks.salt`), so where the moved task stands among the tasks the
  mover reads depends on nothing the mover cannot read; only where that rank is held all the same (a task of another
  workgroup moved there with the same three digits) does the move take the midpoint below it.
  A spread keeps the order of every task in its band, readable or not, and shifts a run of them by one fixed distance
  (`agent_hub.boards.rank.SHIFT`).
  Which tasks the run takes - and whether a move needs a spread at all - depends on every task of the band: the run
  stops at the first task with room behind it, so a readable task further up is shifted exactly when the tasks before
  it, readable or not, stand packed.
  So nothing a reader can fetch may depend on the spread: nothing a client reads of a shifted task changes, it gets no
  frame, and the number of the audit chain's rows a move writes depends on the moved tasks alone (below).
  Why the counter row and no sequence or lock: the first build ranked a new task after the last of its organization
  under the organization's lock, which every create then held from before its events to its commit, and the previous
  hub code, which takes the audit lock before its insert, deadlocked with a create of this release; one sequence of the
  hub told every organization how many tasks the others created.
- **Moves.**
  One task: the write-only `rank {before_task_id | after_task_id}` of `PUT /v1/tasks/{task}/fields`, alone
  or with `status_id`/`status` - the drop on a board is one request; it answers the task row, without a rank.
  Several tasks of one organization:
  `POST /v1/tasks/rank` (1-100, in their new order), a route of its own because the fields route sets values of one
  task and cannot express the order of several relative to an anchor in one transaction; it answers the moved task
  rows in the order named.
  The audit row of a moved task (`task.fields` with `rank` `moved`, or `task.rank` with `cause` `moved`) names the
  anchor only where it stands in the task's own workgroup, so every reader of the row reads it; never a rank.
  A moved task needs
  `task:write`; the anchor `task:read` (an unreadable anchor is answered like an unknown one, invariant 2).
  A
  repetition changes nothing.
  The task list orders by rank with `order=rank` (the children of a task by rank are that
  list with the query `parent = <task>`); its cursor, like the one of a board column's cards, names the page's last
  task and never a rank.
- **A spread.**
  A gap whose midpoint would pass 40 characters is widened: up to 1600 neighbours from the next task above the gap
  upwards - where the band up to the next head has no room, from the gap's lower end downwards - are shifted by the one
  distance until the first of them with room behind it, in the same transaction, their order kept, and the moved tasks
  take their ranks in the widened gap - the midpoints, or where a midpoint is a prefix of the rank above it and leaves
  no room for the next, the shortest rank of each of equal parts of the gap (`agent_hub.boards.rank.place`), so a move
  of several tasks fits whenever the gap holds as many ranks and `409 conflict` (`rank`) means no room.
  A shifted neighbour gets no audit row and no frame: its overwritten rank is kept by the history trigger
  `task_history_rank` in `hub.row_history`, in the move's transaction, which no route answers.
  The act is audited by the request's one spread row: every move request that changes a rank - `PUT
  /v1/tasks/{task}/fields` with `rank`, `POST /v1/tasks/rank` - writes exactly one row `task.rank` with `cause`
  `spread` on its (first) moved task, `shifted` the number of neighbours shifted (0 without a spread), as the last of
  its audit rows (the fields route's final step `finish`, after every other area's rows), whether a spread happened or
  not; no list answers it to a client (`agent_hub.audit.query.HIDDEN`).
  For invariant 5 the overwritten values stay in the history, and the change is audited by that one row of the request
  that made it - on the moved task, not on each neighbour: a deviation from "an audit row of the task it changes"
  decided here, because a row per neighbour would count them in the chain.
  Invariant 2 holds: the audit chain numbers every row of the hub (`seq`), and one request's rows stand together in
  it (the audit lock is held to the commit), so the number of rows a move writes, and their order, must not depend on
  the neighbours; they depend on the moved tasks alone (`tests/platform/hub/boards/test_unseen.py`).
  No list answering a row has a precedent: a row without an organization written by the hub or a device
  (`invite.release`, `relay_grant.put`) reaches no list either; the chain is verified at the hub over every row
  (03-api.md §4.11).
  What `seq` still shows is the base's numbering of rows a reader does not see between two requests - rows of other
  organizations, a `task.create` in a workgroup the reader cannot read -; a move adds a constant to it.
  A bound the hub accepts: a move is refused (`409 conflict`, `rank`) when the 1600 neighbours on each side of its gap
  stand packed, readable or not - which needs more than 1600 moves into one place, each closer than the shift to the
  next -, so that refusal depends on unseen tasks and can tell that unseen tasks stand packed there (so many that,
  with the readable ones, 1600 fill a side), never an ID or a content; it is a further exception to invariant 2 beside the two that section 12 lists, accepted here like the bound
  of a sprint, because the order needs a bound on the length of a rank.
  This
  changes tasks the caller may not write or read - an integrity change of the order that changes no order, like the
  container rule of invariant 1, recorded here as such; the answer names none of them (invariant 2).
  No room, or a
  deadlock with a writer of a neighbour's row, is `409 conflict` (`rank`) and moves nothing.
- **Concurrent writes.**
  The organization's advisory lock of its ranks (`RANK_LOCK`) is place 2b of the one lock
  order `agent_hub.workitems.store.LOCK_ORDER`: after the tree and keys locks, before the base's order and the audit
  lock.
  Only a move takes it: the fields route for a request that names `rank`, the route of many before its rows.
  No insert takes it, so a create and a person request wait for no move, and a write of other fields - also the write
  routes of work logs - takes it not.
  Creates of one organization still follow each other on the row of its task counter from their insert to their
  commit, as before this package.
  The advisory locks never close a circle, rows of tasks still can (a spread locks neighbours after the moved row, and
  the previous hub code takes its locks after its audit row): no path relies on the order alone.
  A deadlock or a serialization failure of a move is `409 conflict` (`rank`); of a move that also names a field of the
  hierarchy or the keys, of every create of a task (with or without a topic) and of the registration of a person
  request after its one retry `409 conflict` (`hierarchy`) - never a failure.
  The tests hold a lock in an open transaction and start the second writer only then, seen waiting (or seen not
  waiting) in `pg_stat_activity`, so every wait and every absence of a wait is shown deterministically; a create is
  driven into a real deadlock the same way, and the deadlocks of the other paths, which no two writers of this release
  reach, are raised by a stand-in at the statement where the database would raise them
  (`tests/platform/hub/boards/test_concurrency.py`, `test_lock_order.py`,
  `tests/platform/hub/operations/test_person_request.py`).
- **Boards.**
  `hub.board` (topic, mode, swimlane, position, version), `hub.board_column` (position, `wip_max`) and
  `hub.board_column_status` (a default status by its category, any other by its ID; a status in at most one live
  column; a change ends the row).
  A topic without a live stored board has the computed default board, addressed
  `default-<topic ID>`: kanban, no swimlane, one column per live status of its workflow.
  A board is written whole with
  `expected_version`; its topic never changes; an archived column stays archived (a new column does what a restored one
  would); bounds 10 live and 50 stored boards per topic, 10 live and 50 stored columns per board, a WIP limit 1-9999.
  Rights by D-906-2's recommendation: admins configure, members read.
- **The board the hub computes** (`GET …/boards/{board}/view`, `…/columns/{column}/cards`, `…/lanes`): over the tasks
  of the topic in the workgroups the caller reads, each live column with its count and its first ten cards by rank, the
  summary by category, and the lanes of the swimlane (assignee, epic - derived from the parents, as `epic_id` -,
  urgency) by their count; all of these are the reader's.
  The WIP count of a column (`wip_count`) and its mark (`over_limit`, never a refusal) are the hub's over all tasks of
  the topic in the column, in every workgroup and without the request's filters, the same for every reader: the
  exception of a bound that invariant 2 names, a number and never a card, key, title or field of an unreadable task.
  The hub part of a query
  (`query`, `tz`) filters every figure but the WIP count; a board is ordered by rank, so a query's order is refused.
- **A status that goes** (the extension of section 1's path for boards): the archive of a status and the change of a
  topic's workflow end, in the same transaction, every row of a board's map naming a status that goes and map the
  status that takes over to the same column where the board shows it nowhere (`board.remap`); each changed board
  gets its next `version`.
  A card stands in the
  column of the status the stored configuration gives its task (`hub.board_status_key`, the twin of `final_status`),
  also while the task waits for the job `workflows.moves`.
- **Watchers:** a move tells no watcher (`notifies` false, WM-16a's rule): the order is no change of the task a person
  is told of; a drop into a column tells them through its status.
- **Sealed:** `board.profile` `{name, columns, quick_filters}` (org scope, admins).
  The quick filters are stored with
  the board here, edited by WM-19 and applied by WM-20; the unit a board counts in is added to this configuration by
  WM-07.
- **Commands of the agent tool:** `board list|show|save|archive|unarchive|view`, `task rank`
  (`agent_platform.boards`); `--before` and `--after` of `task rank` take a key.
- **Not built here, with the package that owns it:** the board page and the label of the situation board (WM-20), the
  configuration page with the quick filters (WM-19), the card and drag and drop (WM-06), sprints, the backlog, the unit
  a board counts in and the refusal to archive a board with an active sprint (WM-07).

**Built by WM-20: the status board of a topic and its sub-pages** (the specification is 06-web.md §12.1h).

- *What it is.*
  The view `board` of a topic, `/o/:org/topics/:topic/board` (`web/src/ui/screens/board/topic-views.ts`, the extension point of section 10, "Built by WM-18"), the first view after the summary, with the full list of one column `/o/:org/topics/:topic/board/columns/:column` and the list of the lanes `/o/:org/topics/:topic/board/lanes`.
  The client reads WM-05's routes `GET /v1/orgs/{org}/topics/{topic}/boards`, `GET …/boards/{board}/view`, `GET …/columns/{column}/cards` and `GET …/lanes`, the sealed `board.profile` of the organization (`GET /v1/scopes/{org}/events`) and WM-02's moves of a task (`GET /v1/tasks/{task}/transitions`).
  For a lane of an epic whose row the store does not hold it reads the epic (`GET /v1/tasks/{task}`), for a quick filter that names a task by its key the query module resolves the key (`GET /v1/orgs/{org}/topics/{topic}/keys/{number}`), and it writes with `PUT /v1/tasks/{task}/fields` and `POST /v1/tasks/rank`.
  It never reads one board alone (`GET /v1/orgs/{org}/boards/{board}`): the boards of the topic carry it.
  It adds no hub route, table, migration, event kind, audit action, notification kind or command (agent-parity.md, rows `boards` and `task-rank`).
  The third mode of the task overview is named "Situation board" while the feature is on, so that "Board" names one thing; its mode and its code in saved views stay `board`.
- *Settled here because the design left it open.*
  1. A drop on a column writes the column's first status, in the column's order, that one of the task's moves leads to, else the column's first status, which the hub judges and refuses in its own words; the client judges no transition.
     The card's place is before the column's first card, in the same request (`rank` of the fields route, one request as this section asks).
     A move within a column is the rank alone, with the arrows "Move up" and "Move down" before or after the neighbour (`POST /v1/tasks/rank`).
  2. The WIP mark shows the column's limit and, when the hub marks it, "Over its limit of {n}"; the hub's `wip_count` is never shown, because it counts tasks a reader may not read (invariant 7).
  3. The quick filters switched on are one query, each in parentheses and joined by `AND`, through the query module of WM-11; only its hub part goes to the hub, and a filter with a part only the browser could evaluate, an order or a problem is not applied, because the board's figures are the hub's: the page says so and reads the board without it.
     The filters switched on are kept in `?qf=`, so a filtered board is a link; such a link reads nothing until the board's profile with its filters is read, and a list whose query changes starts again from its first page.
  4. A board with a swimlane shows the heads of its columns and its first ten lanes, each closed until asked for (C6) and then read with `lane=`; `?lane=` shows one lane as the board, and "Show all {n} lanes" leads to their list.
  5. On a phone one column at a time with the column switch; from `md` the columns side by side, as wide as each other, never scrolled sideways (C12).
  6. After a move every part of the board shown (the board and each open lane) is read again; only the newest read of a part writes its answer.
     Each open lane has its own drag and drop, so two moves in two lanes may run side by side: each write's answer reads every part again and a part takes only its newest read, so the figures shown at the end are those of a read made after the last answer.
  7. The name of an epic's lane is the epic's key and title from the store; where the store does not hold its row, the epic is read once per sign-in and epic, shared with the epic badge of a card (`ui/work/useEpic.ts`), and a failed read is not repeated: the lane then says "An epic you cannot open" and nothing of it (invariant 2).
     The hub's lanes name an epic only by its ID; an epic's row in the lanes' answer would spare these reads and is the hub's to add (WM-05).
  8. "Move down" of the last card shown in a column with more cards stays off and says why: the hub places a card only before or after a task the request names, and the board knows only the cards it shows.
  9. A quick filter that is on and not applied stays pressed, since it is the choice of the address and a press switches it off; it is drawn with a dashed line and described by the notice, which the board and both of its lists show.
  10. On a phone, which shows one column, the column switch follows a moved card to the column it waits in and stays there, and after a refusal shows its old column, so the card, its pending mark or its refusal is in sight and its handle keeps the focus.
  11. A card holds its handle, its link, the arrows and "Move to …" (its face three dots, its name the shared menu's) in one line where the column is wide enough, else the controls stand below the link: ten cards of a column keep the page within the height of a calm page on the desktop (C2, 1,385 px at 1470 × 923).
- *Not built here, with the package that owns it:* the configuration page of a board with its quick filters (WM-19), so the board links no configuration yet; the sprint's name, its choice and its health on a Scrum board (WM-21).
- *100 ms (ADR-1191), reported and not hidden:* the view is the violation `V21` at 500,000 tasks of a topic (a median of 221.7 ms; within the limit at 100,000), the cards and the lanes are `V32` (not measured in CI), and the fields route of a drop is `V39`.
  The read of an epic of a lane is `V60` (at most once per sign-in and epic, for the lanes shown), and the read of the sealed names (`GET /v1/scopes/{scope}/events` with `kinds=board.profile`) is not measured: the route is open in the inventory (section 5), and its measurement `M-PR2241` holds only the reads of `rule.profile`.
  The reads of a topic's boards, of a task's moves and of a task by its key, and the rank route `POST /v1/tasks/rank` were not measured in this package and are partly measured since 2026-12-26, on small test databases only (hub-call inventory `P-PR2817` and `P-PR2900`); this package raises no limit and records no violation.
- *Design acceptance.* [design-acceptance/WM-20](../design-acceptance/WM-20/README.md).

### 4. Sprints, the backlog and story points

**Decision.**

- **Sprints.**
  A sprint belongs to a board and is planned, active or closed; a board has at most one active sprint,
  and the board of a Scrum board shows that sprint.
  Starting a sprint gives it its dates and its goal; completing it
  leaves no open task in it: the open tasks the acting person may write go where the person chooses – the backlog
  or another sprint, within that sprint's capacity bound –, and the open tasks the person may not write go to the
  backlog (the container rule of invariant 1).
  A sprint's stored days are UTC days (invariant 15).
- **Only a board of mode Scrum has sprints** – at every moment every planned or active sprint belongs to a live
  board of mode Scrum.
  Each act that could break this is refused or settles it in the same transaction: a sprint is
  created or restored only on such a board, and a board changes its mode or is archived only without an active
  sprint, its planned sprints being archived with it and all their tasks going to the backlog (the container rule);
  restoring the board restores none of them by itself.
- **A task is in at most one sprint.**
  What a task's earlier sprints were is its history, not a second field.
- **Sub-tasks always follow their parent.**
  A sub-task is never planned on its own: a parent and its open sub-tasks
  are one unit that enters, leaves or changes a sprint whole or not at all, and the unit counts with all its tasks
  against the capacity bound of the sprint.
  A unit is open while its parent or one of its sub-tasks is open, and an
  open unit leaves a completed sprint whole: a parent that is done while a sub-task is open moves with it.
  An epic
  is in no sprint.
- **Story points** are a number field of a task that the hub holds.
  A board counts in points, in remaining time
  (section 9) or in tasks; this unit is part of the board's configuration, and every figure of a board, a backlog
  and a sprint is the hub's, in the board's unit.
- **Sprint health** is a figure set the hub computes over the current tasks of a sprint.
  Its one place is the board
  of the sprint.
- **The backlog** of a board is computed by the hub: the planned and active sprints in their order and below them
  the tasks of the topic in no sprint, by rank.
  Planning is moving a task into a sprint or within the order.
- **Kanban mode** has no sprints; its board may split off a backlog of the tasks not yet begun.

**Where each datum lives.**

| Datum | Where | In clear for |
|---|---|---|
| a sprint: board, number, state, dates, who started and completed it; the unit a board counts in | hub tables | the hub |
| a task's sprint and story points | the task's row at the hub | the hub |
| a sprint's name and goal | sealed event of the organization | members of the organization |

**Compatible.**
A task without a sprint or points is what every existing task is.
An older client never plans; a
previous hub release that moves a task to another topic leaves no task in a sprint of a foreign topic, because the
hub clears what such a write makes invalid.

**Archived, not deleted.**
A planned sprint is archived, its tasks going to the backlog (the container rule); a
closed sprint stays for the reports.

**Rejected.**
*Sprints as labels or a custom field:* sealed, so the hub could neither keep one active sprint nor
compute a burndown.
*Points sealed:* every sprint figure computed in the clients, against E-58.
*Several sprints per
task:* Jira's list of past sprints is the audit history here.
*Sub-tasks planned on their own:* a parent in one
sprint with its parts in another has no meaning on a board, and a bound a parent passes but its parts break is none.

Settled by the package WM-07 in its own pull request, the unit a board counts in, sprint health and the notification
kind of a sprint's start and end (section 9) included (the
pages, with sprint health on the board, by WM-21; the page where the unit is edited by WM-19): routes and their
fields, rights per route, audit and read actions, contracts, database tables and indexes, bounds, pages and their
routes, commands and options, tests.

**Built by WM-07** (amendment of this section and of section 9's kind of a sprint's start and end; the contract is
03-api.md §4.6.14, the tables 02-data-model.md §2.4.11, the contract changes `contracts/changes/WM-07.md`).

- **Sprints** (`hub.sprint`, `agent_hub.workplan.store`).
  A sprint belongs to a stored, live board of mode `scrum`, has the board's next number (1 to 2000) and is `planned`,
  `active` or `closed`; only a planned sprint is archived (`archived_at`, `archived_by`), and a closed one stays.
  Routes: `GET …/boards/{board}/sprints`, `GET …/sprints/{sprint}`, `PUT …/sprints/{sprint}` (create, or the days),
  `POST …/start`, `…/complete`, `…/archive`, `…/unarchive`, `GET …/health`; reading is a member's, planning a member's
  with write access (D-906-2's recommendation: planning stays with everyone who may write the tasks).
  A board has at most one active sprint (`409 conflict`, `sprint_active`; the unique index `sprint_active`).
  Days are UTC days, both or neither, at most 366 days, required for an active or closed sprint; a sprint is started
  with its days, also an empty one.
  Bounds: 20 planned and active and 2000 sprints per board (`413`, scope `board`), and the capacity bound of a sprint
  that the decision above names without a number: 50 tasks, every task of a unit counted (`413`, scope `sprint`;
  `agent_hub.workplan.store.CAPACITY`, the one constant).
- **Deviation, and why** (open for the owner as D-906-13): the capacity is 50 because completing or archiving a
  sprint moves every open task of it in one request, and a parent planned into a sprint moves its sub-tasks with it,
  and every moved task costs a row update with its six history triggers, an audit row (invariant 5) and a frame -
  about 0.5 ms each at a volume like production's: 1,000 tasks took 1,755.8 ms (687.3 ms with one audit append for
  all), above rule E-87's 100 ms; at 100 tasks the median stayed near 60 ms, but a parent with 99 sub-tasks and a
  board's change to Kanban had requests over 100 ms (hub-call-inventory M27).
  For the same reason a board changes its mode to `kanban` or is archived only while its planned sprints hold at most
  50 tasks together (`409 conflict`, `sprint_tasks`: archive some of them first, each an act of its own) - a refusal
  the decision above does not name, which says only that a board does so without an active sprint.
  The alternative is a completion as a job: the act closes the sprint and a job moves its tasks in batches,
  which would lift both bounds but leaves the sprint's tasks in a closed sprint until the job ran.
  A team that plans the 51st task gets `413 quota_exceeded` `{quota: {scope: "sprint", limit: 50, used: 51}}`;
  the agent tool answers `hub_refused`, reason `sprint_full`, `limit` 50 and the words "The sprint holds as many
  tasks as the platform allows (`limit`, every sub-task counted); nothing was changed" and "Plan the task into another
  sprint, or take tasks out with `agent-platform task plan --task <task_id> --backlog`".
- **Only a board of mode Scrum has sprints**: a `PUT` that changes a board to `kanban` and an archive of a board are
  refused while it has an active sprint (`409 conflict`, `sprint_active`) and archive its planned sprints, their tasks
  going to the backlog (`sprint.archive` with `cause` `board_kanban` or `board_archived`); while those sprints hold more
  than `CAPACITY` tasks together it is refused (`409 conflict`, `sprint_tasks`, the deviation above); a restored board
  restores none of them.
  A board of another mode and the computed default board take no sprint (`409 conflict`, `board_not_scrum`).
- **A task's sprint and points** are `task.sprint_id` and `task.points` (a whole number from 0 to 999: the query
  language compares whole numbers), written by the fields route.
  An epic is in no sprint; a sub-task follows its parent - its sprint is the parent's while that takes tasks, else
  none, a completed sub-task keeps the closed sprint it stands in and a reopened one leaves it for the backlog -, and a task whose sprint changes takes its
  sub-tasks with it; a move to another topic leaves a sprint of the old topic's board.
  The trigger `task_tree_sprint` holds these rules for every writer, the previous hub code included (invariant 6), and
  refuses only a task entering a closed or archived sprint (`task_sprint_closed`), which no writer of this release or
  of the previous one sends; the capacity is the routes' check, never the trigger's.
- **A reopened task leaves a closed sprint.**
  The decision above says that completing a sprint leaves no open task in it and that a task's earlier sprints are its history, so a closed sprint holds only completed tasks: a task of a
  closed sprint whose category leaves `completed` - by its status or workflow status in the fields route, by a prompt
  that reopens it, by the previous hub code or any other write - leaves the sprint in the same write, for the backlog,
  a sub-task too (the trigger `task_reopen_sprint`, after the row is written, for every writer).
  A reopen takes no lock of the sprints and so fills none: a reopened sub-task joins its parent's sprint only with a
  later write of its sprint, its parent or its type, which holds the organization's lock of its sprints and checks the
  capacity, or when its parent is planned again.
  The fields route and the prompt name the sprint in the task's audit row `task.fields` (`sprint_id`); the earlier
  sprint stays in the task's history.
  A move of the workflow job keeps a task's category (section 1) and so never reopens one.
  An archived sprint holds no task (archiving moves its tasks to the backlog), so no task is reopened in one.
  The rejected alternative, a backlog that also lists the open tasks of closed sprints, would leave a task in a sprint
  that the decision says it left, and its statement would read every closed sprint of the board.
- **Completing** leaves no open unit in the sprint: a task with its sub-tasks in the sprint is open while one of them
  is, and moves whole (a done parent with an open sub-task moves with it).
  The units the person may write go to the planned sprint the request names, within its capacity, else to the backlog;
  every other open unit goes to the backlog (invariant 1's container rule); each moved task gets an audit row
  `task.fields {sprint_id, cause: sprint_complete}` under the acting person and its frame.
  The decision says "within that sprint's capacity bound" and not what happens beyond it: a completion whose units
  would fill the named sprint beyond `CAPACITY` is refused whole (`413 quota_exceeded`, scope `sprint`) and changes
  nothing - the person completes into the backlog or makes room first -, since moving some units and not others
  would be a choice the person did not make.
  The answer counts `moved` and `to_backlog` over the tasks the person reads (invariant 2); the audit row
  `sprint.complete` names the target and no number.
- **The backlog** (`GET …/boards/{board}/backlog`, `…/backlog/tasks`, `agent_hub.workplan.view`): for a Scrum board the
  sprints that take tasks (the active one first, then the planned ones by number), each with its count, estimate and
  first five tasks by rank, then the open tasks of the topic in no sprint (no epic) with the first ten; each part page
  by page with a cursor that names a task, never a rank; `sprints_planned` the number of planned sprints.
  A board of mode Kanban has no sprints, and its backlog is the tasks of the topic not yet begun (category `todo`); a
  split of that backlog off the Kanban board's columns is no setting of this package.
  Every figure is over the tasks the reader reads, under the hub part of a query.
  The count and the estimate of the tasks in no sprint (and of the Kanban backlog) are over their first 1000 by rank,
  with `more` when there are more: a figure over every such task of a topic grows with the topic (135 ms at 100,000
  tasks, rule E-87), and a team plans from the top of the backlog.
- **The unit a board counts in** is `board.estimate_unit` - `points`, `time` (the remaining estimate of WM-16b, else
  the original one, in seconds) or `tasks` (the default, also of every board stored before) -, written with the board's
  `PUT`; every figure of the board view, the backlog and sprint health is the hub's in that unit.
- **The board of a Scrum board** shows one sprint: the one the request names (`?sprint=`), else the active one, else
  none and no card; its WIP counts are over that sprint's tasks (the exception of a bound, as before).
  The view answers the sprint, an `estimate` per column and in the summary, and `summary.sprint`, the sprint's health.
- **Sprint health** (`agent_hub.workplan.health`): over the current tasks of the sprint the reader reads - not over all
  tasks of the sprint, since invariant 2 names no exception for it -, the estimate and the number of tasks per category
  and the sprint's days, `elapsed` on the reader's day of `tz` (invariant 15).
  Its one place is the board (`summary.sprint`); `GET …/sprints/{sprint}/health` answers it alone for the agent tool
  and a gadget.
- **Per-reader object**: `points_children` and `points_total`, as WM-16b's time sums.
- **Query** (section 6): the fields `sprint` (counted per value) and `points` (the list ordered by it) and the list
  functions `openSprints()`, `futureSprints()`, `closedSprints()`; the condition `points_required` joins the catalog of
  section 1.
- **The notification `sprint.state`** (section 9, WM-16a's mechanism): the start and the completion of a sprint tell
  each assignee of its tasks once, about the first of that person's tasks in the sprint that the person reads; the
  acting person is told nothing; preference key `sprint`.
- **Sealed:** `sprint.profile` `{name, goal?}` (org scope, written by members), entered at every place of the base that
  lists event kinds and at the switch gate.
- **Concurrency.**
  The organization's advisory lock of its sprints (`SPRINT_LOCK`, `agent_hub.workplan.locks`) is place 2c of
  `agent_hub.workitems.store.LOCK_ORDER`: every act on a sprint takes it before the sprint's row and the rows of the
  tasks it moves (all of them in one statement, in the order of their IDs; the writes then move the parents before
  their sub-tasks, on rows already held); the fields route takes it before the
  task's row for a request that names `sprint_id` or `parent_id`; a board write that settles its sprints takes it after
  the configuration lock and before the board's row.
  A write of any other field takes it not, so status, points, person and estimate writes wait for no planning.
  So one sprint per board is active, the capacity is counted as the last planning act left it, and no task enters a
  sprint that a concurrent act completes (`tests/platform/hub/sprints/test_concurrency.py`).
- **Audit:** `sprint.put`, `sprint.start`, `sprint.complete`, `sprint.archive` and `sprint.unarchive` of the
  organization, `sprint.pad` of none; `task.fields` names `sprint_id` and `points` with the causes `sprint_complete`, `sprint_archived`,
  `board_archived`, `board_kanban` and `parent_sprint`; `board.put` names `estimate_unit`.
  An act under the container rule writes one audit row per task it moves, also of the tasks the acting person cannot
  read, because invariant 5 asks for the row on the task it changes; invariant 2 holds for them without an exception.
  The row of a task the acting person cannot read has the hub as its actor and names the person in `by` (with the
  person as its actor it would stand in the person's own actions, which a member's audit list answers).
  The audit chain numbers every row of the hub (`seq`), so the act always writes `CAPACITY` rows - its rows
  `task.fields` and rows `sprint.pad` of no organization, which no list answers, that fill them up - each at a random
  place among them: the places of the rows a reader sees are then alike for 0, 1 or 48 tasks the reader cannot read
  (`tests/platform/hub/sprints/test_unseen.py`).
- **Commands of the agent tool:** `sprint list|show|save|start|complete|archive|unarchive`, `board backlog`, `task plan`
  (`agent_platform.sprints`); `board save --unit`, `board view --sprint`.
- **Not built here, with the package that owns it:** the backlog and sprint pages, the sprint choice and health on the
  board and the sentence of `sprint.state` (WM-21), the page where the unit is edited (WM-19), the reports over sprints
  (WM-12), the table columns of the two fields (WM-25), a name of a sprint in a query (the clients resolve sealed names,
  WM-11).

**Built by WM-21: the backlog and the sprints, the sprint on the board, the sprint and points of a task** (the specification is 06-web.md §12.1j).

- *What it is.*
  The view `backlog` of a topic, `/o/:org/topics/:topic/backlog` (`web/src/ui/screens/backlog/topic-views.ts`, the extension point of section 10, "Built by WM-18"), after the board, with the full list of one sprint `/o/:org/topics/:topic/backlog/sprints/:sprint` and of the backlog proper `/o/:org/topics/:topic/backlog/tasks`.
  On the board of a stored Scrum board the choice of a sprint (`?sprint=`, its open sprints by name) and the sprint's health, its one place; on the task page the section `sprint` of the detail column (`DETAIL_SECTIONS`); in "Create" the sprint and the story points.
  The client reads WM-07's routes `GET …/boards/{board}/backlog`, `GET …/backlog/tasks`, `GET …/boards/{board}/sprints` (`state=active`, `limit=1` and `state=planned`, `limit=20`), `GET …/sprints/{sprint}` and the board view's `summary.sprint`.
  It writes `PUT …/sprints/{sprint}` (create, `{board_id}`), `POST …/start`, `…/complete`, `…/archive`, `PUT /v1/tasks/{task}/fields` (`sprint_id`, `points`) and `POST /v1/tasks/rank`.
  The names and goals are the sealed `sprint.profile` of the organization, read to the start at every visit and written with the shared write of an organization's event (`changeOrgEvent`).
  It adds no hub route, table, migration, event kind, audit action, notification kind or command (agent-parity.md, row `sprints`).
- *Settled here because the design left it open.*
  1. A sprint without a sealed name, or whose newest one this browser cannot open, is named by its number ("Sprint 3"); "Create sprint" takes a name and a goal, both optional, and a goal only with a name, because `sprint.profile` requires its name.
     The sprint is created first under an ID the dialog chose once, then its name sealed; a name that fails after the sprint stands is said, and "Create" writes only the name again.
  2. The page shows the first sprint (the active one, else the first planned one) open, and of the further sprints (at most 19 of the hub's bound of 20) one at a time through the choice "Further sprints (n)", the first of them unless another is chosen, closed until asked for or until a task is moved into it (C6).
     An open sprint shows its first three tasks and the backlog proper its first ten (C3), each with "Show all" to its full list, as the board bounds its columns to their first cards.
     A task is one line where the page is wide enough (its link, its ticket parts and points, the arrows and "Move to …"), and a sprint's name, state, days, figures, goal, acts and "Show all" share its heading line.
     So the fullest backlog the page can show - twenty open sprints, a full active sprint, ten tasks of the backlog proper - stays within the height of a calm page (C2: 1,273 px of 1,385 on the desktop, 2,426 px of 2,532 on the phone, measured by `web/e2e/backlog.spec.ts` and `web/e2e/volume/backlog.spec.ts`).
     The choice follows the board's own choice of a sprint (item 5); a list of every sprint would be a sub-page and a route of its own, and twenty headings break C2 and C3.
  3. Planning is the shared drag and drop of WM-06: the handle or "Move to …" moves a task into a sprint or the backlog (one write of its fields, `sprint_id`), the arrows within its part (its rank), and the backlog is read again after each answer.
     A full sprint (`413`, scope `sprint`) is said in its own words, and so is a sprint the task may not enter (`400` at `/sprint_id`); every other refusal in the shared words.
     The hub answers the latter alike for a sub-task that follows its parent and for a sprint that no longer takes tasks (completed or archived meanwhile, `_check` of `agent_hub.workplan.task_fields`), so the task tells them apart (`followsParent`, `sprintRefusal`).
     A sub-task with a parent reads "stays in the sprint of its parent", every other task that the sprint no longer takes tasks, and the backlog is read again, without that sprint; the refusal names that sprint by the name the page showed, never by its ID.
  4. "Start sprint" proposes today and the 13 days after it, refuses days the hub would refuse before it sends them, and stays off while the board has an active sprint; "Complete sprint" names the target - a planned sprint or the backlog - and says the hub's `moved` and `to_backlog`; "Archive" asks once, since its tasks go to the backlog.
     Why "Start sprint" is off stands in a sentence of the page the button names, as "Create sprint" says its own at the hub's twenty.
     The days are UTC days, as the hub keeps them, so "today" is the UTC day, and the dialog says so with the day it proposes, as the due day of a notification names its UTC day; a day of the reader's zone would be one the hub stores as another.
     A sprint's days and that day show by the language through Intl (`formatDay`), as the dates section and the timeline show theirs (06-web.md §12.3c), never raw.
     A save, start or archive of a sprint or a board archived meanwhile (`409 archived`) is said in its own words, true for each of them: nothing was changed.
     A dialog that saw a refusal (`409 state`: another person or tab acted first, or "Complete" repeated after a lost answer) or a lost answer has the backlog read again when it closes, also by "Cancel", so the sprint shows the state and the acts the hub holds now.
     The hub answers a repeated archive (after a lost answer, or when another person archived first) unchanged with no task moved: where the dialog saw a lost answer, or the backlog showed tasks of the sprint, the page says that the sprint is archived and its tasks are in the backlog, without a count it no longer knows.
     A lost answer is every failure that is no refusal of the hub (no `4xx`), also `HubError('unavailable', 0)` without a response.
  5. The board's sprint choice names the active sprint once, as "Active sprint" (no `sprint` in the request; an address that names it shows it chosen), and the planned ones by name and state; a sprint of the address that is neither (a closed one a link names) stays chosen as "The sprint of the address", and the hub answers it.
     The column's full list and the lanes keep `?sprint=` as they keep `?board=`, and a board of another mode sends no `sprint` (the hub refuses it).
  6. The task page names the task's sprint by its name, else by its number (one read of the sprint), and offers the open sprints of every Scrum board of the task's topic, read when the form opens; an epic has the points alone.
     Where it offers no sprint it says why: the task has no topic, its topic has no Scrum board, or its Scrum boards have no planned or active sprint; a sprint refused as no longer taking tasks is said so, and the form reads the open sprints anew when it opens again.
     "Create" offers the sprint for a task of the standard level only (an epic takes none, a sub-task its parent's) and points for every task, in the write of the fields that follows the capture.
  7. The backlog of a board without sprints (Kanban, or the computed default board) shows the tasks not yet begun as the hub answers them, with their order and without planning.
  8. The backlog applies no quick filter: they are the board's (`?qf=`), and the backlog's parts are the hub's figures of the sprints, whose bound of 50 tasks a filter would hide.
  9. The acts on a sprint are offered as the hub checks them: to a person of the organization, admin or member (`org:member` of the sprint routes, `_member` of `agent_hub.workplan.store`; its `write` only makes a refusal `403`), while moving a task needs the write of its workgroup, as on the board.
     A choice in "Create" holds only a sprint of the chosen topic: another topic clears it, since the hub refuses a sprint of another topic and with it the whole write of the fields.
  10. The full list of a part appends a page without a task an earlier page already holds (a task ranked anew between two reads), so a task stands once, at its first place.
- *Not built here, with the package that owns it:* the page where a board's unit is edited (WM-19), the reports over sprints (WM-12), a gadget of sprint health (WM-24), the palette and bulk edit of sprint and points (WM-26), the table columns of the two fields (WM-25).
- *100 ms (ADR-1191), reported and not hidden:* the backlog, a part of it, the sprints of a board, one sprint and the acts on a sprint (create, start, complete, archive) are the violation `V31` (the former M27; over 100 ms in early runs on work VMs, none in runs 6 to 9, not measured in CI).
  The board view stays `V21`, its cards and lanes with `?sprint=` `V32`, and the fields route of a plan, of the points and of "Create" `V39`.
  The rank route `POST /v1/tasks/rank` and the boards of a topic are partly measured since 2026-12-26, on small test databases only (hub-call inventory `P-PR2817`).
  The read of the sealed names (`GET /v1/scopes/{scope}/events` with `kinds=sprint.profile`) is not measured, as for `board.profile` (section 3, "Built by WM-20").
  This package raises no limit and records no violation of its own.
- *Reused and added:* section 13, "Reused and added by WM-21".
- *Design acceptance.* [design-acceptance/WM-21](../design-acceptance/WM-21/README.md).

### 5. Start date, due date and the timeline

**Decision.**

- **Two standard fields.**
  A task has a start date and a due date, calendar days the hub holds; the start is never
  after the due date.
  Whether a task is overdue is a state the hub answers for the reader's day (invariant 15).
- **The timeline** is a view of a topic computed by the hub: its epics in rank order with their children, each
  with its span – its own dates, else the span of its children.
- **Dependencies are the `blocks` links** of ADR-455, drawn as arrows; there is no second kind of dependency.
- **Editing on the timeline** writes the two fields: by dragging a bar or its end, and by the keyboard.
  The
  timeline zooms by week, month and quarter and pages through time instead of scrolling sideways (C12).

**Where each datum lives.**
The two dates are columns of the task's row at the hub, seen by the hub like every time
of a task.
Nothing of this section is sealed.

**Compatible.**
A task without dates is what every existing task is; the timeline shows it without a bar.

**Archived, not deleted.**
Nothing of this section can be removed; a cleared date is a change kept in the history.

**Rejected.**
*Dates as a custom field of ADR-455:* sealed, so no hub order, no timeline and no notice of a due
day.
*Dependencies of their own:* the `blocks` link is the dependency already.

Settled by the package WM-09 in its own pull request, the due-day job and the notification kind of a due day
(section 9) included (the page by WM-22): routes and their fields, rights per
route, audit and read actions, contracts, database tables and indexes, bounds, pages and their routes, commands and
options, tests.

**Built by WM-09** (amendment of this section; the contract is 03-api.md §4.6.13, the tables 02-data-model.md §2.4.10,
the contracts `contracts/changes/WM-09.md`).
What it settled beyond the decision above:

- **The two dates** are `task.start_date` and `task.due_date`, calendar days of the years 1900 to 2999 or null - one
  bound for the fields route, the contract `work_day`, the CHECKs, the query language and the agent tool
  (`agent_hub.tasks.days.DAY_MIN`, `DAY_MAX`).
  "The start is never after the due date" is judged on the task as the request leaves it: a request may move both
  dates at once; otherwise `400 request_invalid` at the pointers of the dates it names, and the CHECK
  `task_dates_order` holds it for every writer.
  A change of either tells the watchers `task.changed`; a cleared date is kept in the history (`task_history_dates`).
- **Overdue** is `task_reader.overdue`: in no `completed` status and due before the reader's day.
  The reader's day is the day of the time zone of the request's `tz`, UTC without it (invariant 15).
  `tz` is a parameter of the reader mechanism (`agent_hub.tasks.reader`: `Reading`, `PARAMETERS`, a required argument
  of `readers`), so every route that answers `reader` or `readers` takes it, those of later packages included; a field
  reads the options with `reader.current()` and keeps its signature.
  A completed task and a task without a due date are never overdue.
- **The timeline** is `GET /v1/orgs/{org}/topics/{topic}/timeline` (`org:member`): the epics of the topic in the
  workgroups the caller reads by rank, or with `parent` the children of one epic of the topic (another `parent` is `404`
  like an unknown one).
  The span of a row is its own bar where it has a date, else the bar of its direct children; a tree lives in one
  workgroup (invariant 3), so no span tells of a task the caller cannot read.
  The dependencies are the `blocks` links between two rows of a page, with `late`; a link to a task outside the page -
  every link to a task the caller cannot read among them - is neither answered nor counted, so the answer is the same
  whatever unreadable tasks exist (invariant 2).
  The summary counts over the epics of the topic the caller reads and their children.
  The window is at most 731 days, the 91 days from the reader's day without one; rows are not filtered by it.
  Pages of at most 100 rows (default 50) with an opaque cursor that names the last row, never its rank.
- **The query** has a sixth kind of value, `day`, for the fields `start` and `due`: a day is compared as it is, a
  duration or a function of the reader's day by the day of its instant in the request's zone; an instant is refused, as
  for the client's custom field of type date.
- **The condition** `due_date_required` joins the catalog of section 1.
  The hub judges conditions only while the feature is on, which is also when `due_date` can be set.
- **The due-day job** `dates.due` and the kind `task.due`: section 9, "Built by WM-09".
- **Not built here, with the owner named by the package list:** the timeline page, the dates on the task page and in
  "Create", and the sentence of `task.due` (WM-22); the table columns, groups and import columns of the dates (WM-25);
  the trigger "a due day reached" (WM-14).

**Built by WM-22: the timeline, and the dates on the task page and in "Create"** (pull request #2179; the
specification is 06-web.md §12.1b).

- *What it is.*
  The view `timeline` of a topic, `/o/:org/topics/:topic/timeline` (`web/src/ui/screens/timeline/topic-views.ts`, the
  extension point of section 10, "Built by WM-18"), with its full list `/o/:org/topics/:topic/timeline/all` (also with
  `?parent=<epic>`); the section `dates` of the task page's detail column (`DatesField.tsx`); the start and the due date
  in the one capture form (`CaptureWork.tsx`, `captureFields`).
  The client reads WM-09's route `GET /v1/orgs/{org}/topics/{topic}/timeline` and writes the dates with
  `PUT /v1/tasks/{task}/fields`; it adds no hub route, table, migration, event kind, audit action, notification kind or
  command, and no hub call changes (agent-parity.md, row `work-timeline`).
  The sentence of `task.due` that WM-09 named for this package was built by WM-17 already
  (`web/src/core/notifications/work-kinds.ts`, section 10, "Built by WM-17"); this package adds none.
- *Settled here because the design left it open.*
  1. The reader's day is the hub's: the client computes no "today".
     A read without a period gets the hub's 91 days from
     the reader's day (WM-09), and the page takes the start of that window as "today" - for the mark on the axis and
     for "Today", which drops the period from the address again.
     The read names the reader's zone in `tz` and is made again for the UTC day once the hub refused the zone, as every
     read of the per-reader object does (`core/work/zone.ts`).
     Only the newest read of a page writes its answer: each read of the epics or of an epic's children takes a ticket,
     and an older read answered after a newer one - another period, a read again after a move - or after the page went
     is dropped.
     The topic shell already starts anew for another organization or topic (`TopicShell`, WM-18), so both screens
     are mounted anew then; only a change of `?parent=` keeps the full list mounted, so the full list is keyed by its
     epic as well and starts again from its first page.
     The organization and topic part of both screens' keys is a second guard that does not rely on the shell.
  2. The zooms are a number of days shown at once - weeks 28, months 91 (the hub's default window), quarters 364 - and
     the period is `?from=` in the address (`?zoom=` for a zoom other than months), so a period is a link.
     "Earlier" and "Later" page by a whole period; nothing scrolls sideways (C12), also on a phone, where the bars
     stand below the names.
  3. The landing page shows the hub's first ten epics by rank (C3) with "Show all {n}" to the full list; an epic's
     children are closed until asked for (C6) and then show the first ten of the period with "Show all {n} children"
     to the full list of that epic.
     The full list reads pages of 100 by the hub's cursor ("Load more"), searches key and title (titles are sealed,
     D-906-11 case 1) and orders by rank, or by start once every page is read - an order of the pages read so far would
     look like an order of the whole list.
  4. A bar has two handles: the one at its start moves the whole bar (both dates by the same days, one write), the one
     at its end moves the due date.
     They are the shared drag and drop of WM-06 with the days of the period as its places: Space lifts, the arrows go
     day by day, Space or Enter drops, Escape puts it back, by pointer and touch the same.
     A span the hub derives from the children is no date of the epic: it is drawn dashed, has no handle and is changed
     on the children.
     A bar shows its drop place with the pending mark until the hub answered; then every page shown is read again, so
     the spans and the links are the hub's, or the bar stands at its old place with the refusal in words - a start
     after the due date in its own sentence, every other refusal in the shared one.
     An item of the drag and drop is named by its task first ("PAY-1 Payments revamp (due date)"), so every shared
     sentence that starts or ends with it reads right.
  5. The arrows are drawn between the bars the chart shows, measured where they stand; each row also names its
     dependencies in words (the link's description), a late one as late, so no arrow is the only way to know one.
     On a phone, where the bars stand below the names and an arrow would cross them, the words are shown instead of
     the arrows.
     The axis names every second Monday in the month view, the months in the quarter view (the period names the
     years), and every second mark on a phone; each mark is a short line below the names.
  6. The dates of the task page change in a small form of two native date fields (1900 to 2999), opened by "Change
     dates"; "Save" sends only what changed, an emptied field clears its date; the form says a start after the due date
     before it sends anything, and the focus goes back to "Change dates" at once and stays there while the write waits.
     The capture form takes the two dates in the same write as type and parent, sends none while the start is after the
     due date, and keeps them when the type changes; the failed write after a capture names the dates as well.
- *The switch* (invariants 10 and 11).
  Off, and on a hub from before it, the two routes are the not-found page, the view is not in the topic's navigation,
  the task page has no section `dates`, the capture form has no date fields, and nothing of this package is read.
- *Calm pages* (invariant 13).
  No entry of the calm guard's allow-list; the full list uses the sub-page shell and is entered into the one-place
  check; both pages are measured by the volume gate (`web/e2e/volume/timeline.spec.ts`; the data set gives the first
  topic 150 epics with their dates and 100 `blocks` links, `timeline_*` of `scripts/hub_test_volume.py`).
  They enter the page budget (`HELD`) with the numbers of a run of the volume gate, which only a person starts.
  The view, its full list and the area `timeline` of the texts load on first use.
- *Design acceptance.* [design-acceptance/WM-22](../design-acceptance/WM-22/README.md).
- *Reused and added:* section 13, "Reused and added by WM-22".
- *Exceptions to the invariants:* none.

### 6. The query language

**Decision.**
A query language beside the existing simple filters, with one grammar:

```ebnf
query      = [ or_expr ] [ order_by ] ;
or_expr    = and_expr { "OR" and_expr } ;
and_expr   = not_expr { "AND" not_expr } ;
not_expr   = [ "NOT" ] primary ;
primary    = "(" or_expr ")" | clause ;
clause     = field compare value
           | field [ "NOT" ] "IN" ( "(" value { "," value } ")" | list_function )
           | field "IS" [ "NOT" ] "EMPTY"
           | field ( "~" | "!~" ) string ;
compare    = "=" | "!=" | "<" | "<=" | ">" | ">=" ;
order_by   = "ORDER" "BY" field [ "ASC" | "DESC" ] { "," field [ "ASC" | "DESC" ] } ;
field      = identifier | "cf" "[" string "]" ;
value      = string | number | date | duration | key | function ;
function   = identifier "(" [ value { "," value } ] ")" ;
list_function = identifier "(" [ value { "," value } ] ")" ;
identifier = letter { letter | digit | "_" } ;
key        = upper { upper | digit } "-" digit { digit } | "#" digit { digit } ;
string     = '"' { char | '\"' | '\\' } '"' | bare ;
bare       = ( letter | digit | "_" ) { letter | digit | "_" | "." | "-" } ;
number     = [ "-" ] digit { digit } [ "." digit { digit } ] ;
date       = digit digit digit digit "-" digit digit "-" digit digit ;
duration   = [ "-" | "+" ] digit { digit } ( "d" | "w" | "h" | "m" ) ;
```

Keywords and field names are case-insensitive.
`cf["<name>"]` names a custom field of ADR-455.
Which reading wins
where a text fits several productions – `bare`, `number`, `date`, `key`, a function name, a keyword – is fixed by
the shared vectors of WM-10.
A `function` answers one value and stands wherever a value stands, also inside a
bracketed list; a `list_function` answers a list and stands only after `IN` or `NOT IN`.
Which name is which is part
of the field lists: the functions of sprints (open, planned, closed), of the children of a task, of the tasks
linked to one and of what the reader watches are list functions; the current user and the functions of the reader's
day answer one value.

- **Who evaluates what.**
  A predicate over a value the hub holds – an ID, a code, a number, a date: topic, key, type,
  status and category, priority, people, sprint, parent, epic, resolution, points, dates, estimates, watcher,
  workgroup, the agent's situation – is evaluated by the **hub**, as a filter of the existing task list and of the
  existing counters.
  A predicate over a sealed value – title, description, label, repository, a custom field – is
  evaluated by the **client** over the rows the hub answers, with the bounded scan of ADR-086 and its count of
  searched tasks.
  The client splits a query into the two parts: the hub part goes to the hub, and the client part is
  evaluated by the client.
  A query that cannot be split that way has no hub part: the client evaluates every predicate
  of it over the scan.
  **The client can evaluate a predicate over a value the hub holds only when the rows the hub
  answers carry that value.**
  A query that cannot be split and holds a predicate over a hub-held value the rows do not
  carry is refused by both parsers, with the query language's error for it.
  The package that adds a field says in the
  field's description whether the rows carry it; WM-10 owns the rule and its shared vectors.
  For watchers the row with
  its per-reader object carries the reader's own watching only, so a predicate about another person's watching is
  hub-only.
- **Counting and ordering.**
  For the hub fields of the language the hub also answers the count of a query's result per
  value of a hub field and orders the task list by a hub field (`ORDER BY`); on the base it counts by status, urgency,
  overview and situation and orders by creation, activity, urgency and the consumption figures, no more.
  WM-10 owns
  this mechanism, and the package that adds a hub field registers it for grouping and ordering with the field's
  description, as it does for filtering.
  An order or a group by a sealed field stays the client's (D-906-11).
- **Names never reach the hub.**
  A name in a query (a status, a sprint, a person, a topic) is resolved by the client
  to its ID through the sealed profiles; the hub receives a tree of IDs and codes and never the query text.
- **Functions** resolve against the reader (the current user, what the reader watches, the reader's day and week) or
  against stored state (the open, planned and closed sprints, the children of a task, the tasks linked to one).
  A
  function of the reader's day is resolved for the time zone the request names (invariant 15): by the hub in the hub
  part.
  Inside the part of a query the client evaluates – the client part of a split query and every predicate of a
  query that cannot be split – the client makes every day-dependent comparison, a function of the reader's day and a
  time value compared with a day alike, for the same time zone it sends to the hub.
  The web client names the reader's
  zone and the agent tool the zone of the machine it runs on.
  A day range of a saved view (ADR-455 §6) keeps its
  meaning, the reader's own calendar, now through the time zone of the request.
- **One grammar and one shared set of vectors** for the web client and the agent tool: both implement parser,
  resolver and splitter and are tested against the same vector files, as the crypto vectors are.
  A package that
  adds a field to tasks adds the field to the language in the same change.
- **No query is parsed on a device.**
  The session tool that lists tasks runs on a device and gets no query: parsing
  and resolving are rules over sealed content ([E-76](../KONZEPT.md#e-76)); an agent uses the agent tool, which is
  the user's client of the hub also where its copy runs in a guest
  ([ADR-820](820-a-device-decides-nothing.md), open decision D-820-6).
- **Where a query is used:** on the task overview beside the simple filters, with completion of fields, operators,
  values and functions; in a board's quick filters, in dashboard gadgets and in a rule's condition (hub part only);
  with the agent tool and, as the resolved tree, in the API.
- **Saved filters.**
  A query is kept in a saved filter, owned by its author and shareable like a saved view; it is
  the saved form of a query the order asks for.
  The saved view of ADR-455 keeps its form and gets no query.

**Where each datum lives.**

| Datum | Where | In clear for |
|---|---|---|
| the resolved tree of a query (IDs, codes, numbers, dates) | a parameter of a list or count request; the hub keeps of it what it keeps of the other filters | the hub |
| the text of a query; a saved filter with its name | the client; sealed events of the organization | members of the organization |

**Compatible.**
The simple filters and the saved views keep what they select, and an existing request to the list or
the counters is answered as before; the routes gain the query as a further filter, with groups and orders.
Among
what changes behind the switch is who evaluates the table's sorts, group counts and ranges over values the hub holds
(Context).
A saved filter is a new sealed object that an older client does not list.

**Archived, not deleted.**
A saved filter is removed from the lists by a mark in a newer version of it, as a saved
view is; every version stays stored.

**Rejected.**
*The text parsed by the hub:* names are sealed, so the hub cannot resolve a status by its name.
*Search and count routes of their own:* they would list and count tasks a second time beside the routes that do it
(`REVIEW.md`, "Use what already exists").
*Everything evaluated in the client:* no exact counts and a scan for every
query.
*A query inside the saved view:* an older client applies a view without the parts it does not know and would
show wrong rows.

Settled by the package WM-10 in its own pull request (the web client's parser and query field by WM-11): routes
and their fields, rights per route, audit and read actions, contracts, database tables and indexes, bounds, pages and
their routes, commands and options, tests.

**Built by the package WM-10** (pull request #973; the contracts are `contracts/changes/WM-10.md`, the routes
03-api.md §4.6, the commands 11-agent-access.md).
What it settled:

- **No route, no table.**
  The hub part of a query is the parameter `query` of the three existing routes
  `GET /v1/workgroups/{wg}/tasks`, `GET /v1/orgs/{org}/tasks/counts` and `GET /v1/me/tasks/counts`: the JSON text of
  a tree `{where?, order?}` of field names, operators, IDs, codes, numbers, days and function names.
  Rights and read
  actions are those of the routes; nothing is written, so there is no audit action and no database change.
  The
  fields and functions of the package read three existing tables and no other: `hub.task` (every field but two),
  `hub.task_attention` (`overview` and `situation`) and `hub.task_link` (`linkedTasks`, which reads `hub.task` once
  more for the task it names).
- **Fields on the base** (the hub's registry, `agent_hub/<area>/query_fields.py:FIELDS`; with the clients' fields in
  `contracts/query/fields.json`): `task`, `number`, `workgroup`, `topic` (alias `project`, D-906-1), `status`,
  `priority` (alias `urgency`), `assignee`, `reporter` (alias `owner`), `created`, `updated` (alias `activity`),
  `closed`, `state`, `overview`, `situation`.
  The rows carry every one of them.
  Sealed, evaluated by the client:
  `title` (alias `summary`), `description`, `text` (both), `label` (alias `labels`), `repository` (alias `repo`),
  `github_org` and `cf["<name>"]`.
- **Functions** (`FUNCTIONS` of the same files): one value - `currentUser()`, `now()`, `startOfDay()`, `endOfDay()`,
  `startOfWeek()`, `endOfWeek()` (a week is Monday to Sunday; each of the four of a day or week takes an optional duration that moves now first;
  an end is the first instant after the day or week) -; a list - `linkedTasks(task[, kind])`, whose rows the task rows
  do not carry: the first predicate only the hub evaluates.
  The functions of sprints, of the children of a task and of
  what the reader watches come with the packages of their data.
- **Where a later package enters a query field or function** - three places, in one pull request. (1) The hub's
  registry: a file `agent_hub/<area>/query_fields.py` with `FIELDS` and `FUNCTIONS`, which the hub discovers; no
  module of the query core is edited. (2) The shared list `contracts/query/fields.json`, which the web parser of
  WM-11 reads. (3) The agent tool's tables `HUB_FIELDS` and `FUNCTIONS` of `agent_platform.queryplan`, which that
  package edits by hand: the tool cannot import the hub and has no discovery of its own.
  A function that answers a
  time has its own row in `MOMENTS` of the same module as well, which computes it where the client evaluates; no
  function is computed by the form of its name, and a function without a row fails where it would be computed (a
  test keeps the rows equal to the functions of a time in `FUNCTIONS`).
  Two tests keep the hub's registry and the
  tool's tables equal to the shared list, so a field entered in one place only fails them.
- **Input that is no input of the language** is refused by the part that reads it, with that part's own refusal and
  never with a failure: the parser and the resolver of a client, the hub's check of a tree, the hub's check of a
  cursor (its shape is checked before anything of it is used, and its text is at most 256 characters), the zone name,
  a stored filter a client reads back (one that does not fit the contract is no filter; one whose text is no query
  ends a search with the parser's refusal), and the rows a client evaluates (a hub value of another kind than its
  field ends a search with `response_invalid`; a sealed value that is not of the type of its field is no value,
  "A sealed value is read by the type of its field" below).
  Each has a test with a fixed seed that feeds it input
  of any shape.
- **A value is checked completely where it enters**: its form, that it names something that exists, and that
  everything later computed from it exists.
  After that check no step can fail on the value - the statement of the
  hub, the comparison of a client, the writing of a cursor or of a sealed filter.
  The hub's check of a tree and the
  client's parser and resolver take the same values (`contracts/vectors/query/values.json`, which both are tested
  against).
  Per kind of value, what is computed from it later and what the check therefore asks:
  - an instant: the end of its millisecond, and its day in every zone - it is an instant of the calendar (no
    `2026-02-31T…`) in the years 1900 to 2999, like a day, so the end of its millisecond is always a time;
  - a day: its first instant and that of the day after, in every zone from UTC-12 to UTC+14 - the years 1900 to
    2999;
  - a duration: now moved by it, forward and back, and the start and end of the day or week of that moment - at
    most five digits, so the moment stays within the years 1 to 9999 of a time, with its week;
  - a number: every part holds it - an integer of at most 2^53 - 1 in either direction, compared in the statement
    as a 64-bit integer whatever the width of the column; the number of a handle is at least 1;
  - an ID: a UUID in its canonical writing; a code: one of the field's closed list;
  - a text (a client's value only; the hub's tree holds none): characters only - half of a surrogate pair is
    refused, in a query and in the name of a filter, because nothing could seal or send it; a text is compared
    in the client and never becomes a pattern of the database;
  - a list: one to 100 values, each checked as a value; the same value twice is the value once;
  - an argument of a function: a duration, a task, a code of the function's list, or a person (below);
  - `tz`: `UTC` or a region's zone the zone database lists (below);
  - a cursor: its shape, and that the hub's own writing of its values is the text it was given.
    A test with a fixed seed builds queries from the grammar with values from these edges and runs each one the
    client accepts through the hub's statement on PostgreSQL and through the client's evaluation, and compares the
    rows both select.
- **The arguments of a function** are of four kinds (`ARGUMENT_KINDS` of `agent_hub.tasks.query`): a duration,
  a task (its ID or the number of its handle), a code of the function's closed list, and a person - a user ID, or
  a function that answers a person and is given no arguments (`currentUser()`), which the hub resolves for the
  reader before it asks the registered function.
  In a tree it is written like every function, `{fn, args: []}`
  (`args` may be left out when it is empty): one writing of a function, as a value and as an argument, which the
  clients send, the hub takes and the contract states (`query_call`, `query_person_call`).
  No function nests
  deeper than that one step - in a query text as in a tree: a function stands among the arguments of a
  function, and none among the arguments of that inner one.
  The grammar's `function` would nest without end;
  no function of the language takes more, so the parser counts the functions around a value before it reads
  the next one and refuses the third at its name (`too_deep`), and the resolver takes the inner one only
  without arguments.
  The list functions of the
  grammar's list need no other kind: those of sprints take none or a code, those of a task's children and links a
  task, and what a person watches a person - so a later package only registers its function.
- **The form of a hub field** is one SQL expression over the task row (`hub.task t`): one value per task.
  A value
  the task row does not hold but other rows of the task do - its overview and situation, from its attention
  record - is a field with a derived source (`QueryField.derived`): a sub-select of at most one row per task,
  joined once per task for the whole tree.
  A relation
  with many values per task - the watchers of a task, its sprints, its children - is no field; the package of its
  data offers it as a list function that answers the tasks of the relation and stands after `IN` and `NOT IN` of
  `task`, as `linkedTasks` does.
  Such a function answers nothing of a task the caller cannot read (invariant 2).
  Both forms can stand for one datum: "the watchers of a task" is such a list function, while a predicate on the
  reader's own watching has one value per task and reader and may still be a field of WM-16a, whose value the
  per-reader object of the row carries ("Who evaluates what" above).
- **Two-valued.**
  A clause over a field without a value is false, also `!=` and `NOT IN`; `NOT` is the plain negation;
  `IS EMPTY` asks for the missing value.
  The hub over its tables and a client over the rows therefore agree without a
  third truth value, and the shared vectors hold the cases.
- **A sealed value is read by the type of its field.**
  A sealed value is what a member wrote, and the hub cannot
  check a sealed body.
  So a client reads every sealed value through one step before any operator or any order sees
  it (`agent_platform.queryplan.usable`), which answers the value or no value by the type of the field:
  - a text - the title, the description, the repository, the GitHub organization, a custom field of the type
    text, and the option of a single choice - is a text of at least one character;
  - a set - the labels, a multiple choice - is a list, of which the texts of at least one character count and
    every other element is left out; a list of which nothing is left is no value;
  - an integer is an integer of at most 2^53 - 1 in either direction, never a boolean.
    A known limit of the base
    for the parity of WM-11: the JSON number `5.0` is `5` for a browser, while the agent tool's check of a
    `task.fields` body (`customfields.stored_value`, ADR-455, not changed here) takes only what its JSON reader
    gives as an integer - a body that holds `5.0` does not fit for the tool and locks the labels and values of the
    task.
    The vectors hold no such number;
  - a date is a calendar day `YYYY-MM-DD` of the years 0001 to 9999 - a stored day is not bound to the years a
    query names;
  - a boolean is true or false.

  **A sealed value that is not of the type of its field is no value, exactly like a missing one:** every
  comparison with it is false - also `!=`, `NOT IN` and `!~` -, `IS EMPTY` is true, `IS NOT EMPTY` is false, and an
  order puts the task after those with a value.
  Whether a label or an option of an ID exists is not asked: an ID
  that names none (an option removed from its field) is a value and equals no name of a query.
  Of a set, `=` and
  `IN` hold when one of the named values is held, `!=` and `NOT IN` when none of them is.
  The field `text` holds
  the title and the description: `~`, `=` and `IN` hold when one of the two matches, `!~`, `!=` and `NOT IN` when
  neither does, and it has no value when neither is a text.
  `evaluate.json` holds every pair of a field and an
  operator with a value that matches, one that does not, a missing one and values of other types (`clauses`), and
  a test fails when a pair of the field lists has none.
- **What the reader cannot open is locked, never empty.**
  The sealed fields of a task lie in two sealed objects,
  and each is built in its own way.
  The fields of the task (`task.fields`: the labels and the custom field values)
  are one full set: the newest verified event replaces the earlier ones whole (ADR-455), so they are locked
  together - when that newest event is sealed under a key the reader does not hold, or when its body does not fit
  the contract (`customfields.Values`).
  The ticket (`task.meta`: title, description, repository, GitHub
  organization) is built field by field, each from the newest event that carries a text for it (an event may carry
  the title alone), so it is locked **per field**: a field of the ticket is locked when an event of the task that
  the reader cannot open is newer than the newest readable event that carries a text for it - the locked event
  could hold the field's current value -, also when no readable event carries it; otherwise it is the readable
  text, or no value when no event of the task, readable or locked, could carry it
  (`agent_platform.tasksearch.ticket_fields`).
  So for a member granted after a key rotation, who holds only the key
  of the current epoch (04-crypto.md §5.10): an older event with title and description that is locked and a newer
  readable one with the title only give the title as a value and the description, the repository and the GitHub
  organization as locked.
  An event that does not verify is no event of the task and is passed over, in both
  objects.
  What a task holds of a sealed field therefore has three answers, given in the one place every operator
  and every order reads a sealed field (`agent_platform.queryplan._sealed_value`): a value, no value, or
  **locked**.
  A locked field passes no clause - no comparison, and neither `IS EMPTY` nor `IS NOT EMPTY`, because
  what it holds is unknown (ADR-455: shown as locked, never as empty); `NOT` stays the plain negation, so
  `NOT title IS EMPTY` selects a task whose title is locked.
  A field that is simply not set is no value, and
  `IS EMPTY` finds it.
  A lock hides nothing else: a task with locked fields of its ticket is still found by the
  readable ones, by its labels and by its custom fields, and the other way round.
  **The field `text` is the one
  field over two parts, and with one part a text and the other locked only what is certain passes:** `~`, `=` and
  `IN` hold when the readable part matches - a match is certain - and are not passed when it does not, because the
  locked part could match; `!~`, `!=` and `NOT IN` need both parts not to match and are not passed; `IS NOT EMPTY`
  holds, and `IS EMPTY` is not passed.
  With one part locked and the other no text, or with both locked, `text` is
  locked.
  An order by a sealed field puts a locked task and a task without a value together after those with one,
  in either direction, among themselves by the task ID descending.
  `task search` shows `meta_locked: true` on a
  row when any field of its ticket is locked - a null `title` is then unknown or missing, and a search over the
  fields of the ticket may have passed the task over - and `fields_locked: true` when its labels and custom field
  values are, with `labels: []`; every row carries both flags.
  **The count of a scan says how many rows a lock
  kept out:** `count.locked` is the number of scanned rows the search did not list and whose answer hangs on a
  locked field (`agent_platform.queryplan.passed_over`) - what the reader can open does not fix it: a clause over a
  locked field is unknown, `AND` is false with one false part and `OR` true with one true part whatever the unknown
  ones hold, so a row the readable fields rule out is not counted.
  A result with `locked` above 0 is certain for
  the rows it lists - except a row listed through `NOT` over a locked clause, the plain negation above - and
  unknown for those rows: each of them may belong to the result.
  The web client of WM-11 shows it as locked, as its
  lists do (ADR-455).
  `clauses` of `evaluate.json` hold, for every pair of a sealed field and an operator, a
  locked row; for a field of the ticket also a row that is readable beside locked ones, and for `text` its rows
  with one part locked.
  The edit of a ticket (`tickets.editable_meta`) is not changed by this package.
- **A code a client does not know** - a hub newer than the client added it to a closed list - is a text of the
  row and no problem of it.
  In the part a client evaluates it passes no comparison of its field - also `!=` and
  `NOT IN`, which the newer hub passes for the same task where the clause stands in a hub part -, it is a value
  for `IS EMPTY` and `IS NOT EMPTY`, and an order by the field puts the task last.
  A known limit of two
  versions: the same clause can select such a task in a hub part and not in a client part, until the client
  knows the code.
- **A time against a day** is compared with that day of the reader: `=` on it, `<` before its first instant, `<=` up to
  its last, `>` after its last, `>=` from its first.
  A duration as a value (`created >= -7d`) is now moved by it: days
  and weeks move the wall clock of the zone, hours and minutes the instant.
- **A time has the resolution of the API: milliseconds** (03-api.md §1).
  The hub's tables hold microseconds, the
  rows it answers milliseconds.
  An instant in a query - one the request names, now, now moved by a duration, a
  function of the day - is therefore its millisecond: the hub compares a stored time with the range `[i, i + 1 ms)`,
  as it compares it with the range of a day (`=` inside it, `<` before it, `<=` up to its end, `>` after it, `>=`
  from its start), and a client compares the millisecond time of the row with `i` cut to milliseconds, which is the
  same.
  An order by a time orders by the stored time cut to milliseconds; within one millisecond the task ID
  decides, at the hub and in a client alike.
- **The time zone of a request** is the parameter `tz` of the three routes: `UTC`, or the name of a zone of a
  region of the zone database (`Europe/Zurich`, `America/Argentina/Buenos_Aires`, `Etc/GMT+2`); UTC without it.
  No other name the zone database holds is taken - not `localtime` or `posixrules`, which are the zone of the
  machine the hub runs on, not `Factory`, `posix/…`, `right/…`, an old name without a region (`US/Pacific`,
  `CET`) or a path.
  The name must be one the zone database lists (`zoneinfo.available_timezones`): it is asked
  against that list, never against the file system alone, which on a machine that ignores case would load
  `Europe/zurich`.
  The agent tool takes the same names (`--tz`, and the name of its machine's zone); the request
  schemas of the three routes state the form as their pattern, and a test keeps the pattern, the hub's rule and
  the tool's rule equal.
  The agent
  tool sends the zone of its machine (`TZ`, else where `/etc/localtime` points, else `/etc/timezone`, else UTC) or the
  one its option names, and every answer names the zone that was used.
  **Known limit:** the old names of
  the zone database (`Asia/Calcutta`, `Europe/Kiev`, `Asia/Saigon`, `America/Buenos_Aires`) are not in the zone
  list of the hub's image (`python:3.12-slim`, whose zone database comes without them), so a client whose
  machine lists such a name and reports its zone under it is refused at `/tz` with every query (a machine that
  does not list the name itself sends UTC).
  No table of old names is
  kept: the agent tool ends such a search with `tz_invalid` and says to name the zone under its current name
  (`--tz Asia/Kolkata`), and the web client of WM-11 handles the zone a browser reports the same way.
- **Split.**
  The top-level `AND` parts whose clauses are all over hub fields are the hub part; the others the client
  part.
  A client part that holds a list function, or a predicate over a hub field the rows do not carry, is refused by
  the client's splitter with the code `not_evaluable`.
  The text above says "refused by both parsers": a parser
  reads the text alone and knows no field, so each client refuses such a query in the step after its parser,
  where it splits - with the same code in every client, as that text asks.
- **Order.**
  `ORDER BY` goes to the hub when the query has no client part and every field is one the hub orders by -
  `number`, `priority`, `created`, `updated`, `closed` on the base -, at most three fields; a task without a value
  comes after those with one in either direction, and the task ID, descending, ends every order.
  Otherwise the client
  orders the rows it scanned (also by `title` and by a custom field of type integer, date or text).
  The hub orders by
  no person, topic or workgroup: their names are sealed, and an order by ID is none a person can read.
  An
  `ORDER BY` a field that neither side orders by - `task`, `workgroup`, `topic`, `status`, `assignee`, `reporter`,
  `state`, `overview`, `situation`, `description`, `text`, `label`, `repository`, `github_org`, a custom field of
  type single, multi or bool - is refused by the resolver with `order`, as is a field named twice in an order.
- **Grouped counts.**
  The counters take `group`, a field registered for grouping - `workgroup`, `topic`, `status`,
  `priority`, `assignee`, `reporter`, `state` on the base -, and answer `groups`, the tasks `total` counts per value,
  from the same statement as the counters: at most 200 values, and whether those are all.
- **Bounds.**
  The parameter at most 8192 characters; a tree 8 nodes deep, 50 clauses, 100 values of a list, 3 order
  fields, 4 arguments; a query text 4000 characters, as written and in its normal form, with 8 nested brackets
  and 2 functions inside one another; a day and an instant in the years 1900 to 2999; a duration five digits;
  one statement of a request with a query 10 seconds - each statement on its own, so a request of several
  statements can take a multiple of it, and the time a statement waits for a lock counts.
- **No input drives a part deeper than its bounds.**
  Every descent that input drives is counted before it is
  taken: the brackets and the functions of a text in the parser, the nodes of a tree in the hub's check (the
  JSON reader's own limit of nesting is taken as no JSON).
  The tokenizer does not descend; the resolver, the
  splitter, the evaluator and the writer of the statement walk a tree that passed those bounds.
  A test per
  part feeds every production that leads back to itself as often as the bound of the text allows - 4000
  characters of `(`, of `NOT`, of `f(`, of lists, of `cf[`; the deepest JSON of 8192 characters per key - with
  a stack so small that a descent per repetition would overflow it, and expects the part's own refusal.
- **The cost of a statement.**
  The bounds of a tree bound its text, not the work of the database; so the
  statement of a tree costs its clauses plus its sub-selects, never their product with the tasks. (1) The
  sub-select of a list function names no task of the row, so the database runs it once per request; the
  writer of the statement refuses one that does.
  For `linkedTasks(#n)` the handle is the task of that number in
  a workgroup the caller reads; a link joins two tasks of one organization, so that is the task of the row's
  organization. (2) A derived source is joined once per task, however many clauses read it. (3) The tasks a
  clause names are compared as two arrays, their IDs and their numbers.
  Measured on PostgreSQL 16 over one
  workgroup of 40,000 tasks, one of them with 999 links: fifty clauses of `linkedTasks(#n)` 0.2 s (before
  104 s), fifty of `situation` 0.04 s (before 12 s), the slowest of 313 worst trees of the bounds - every field
  with every operator, the largest lists, `NOT`, groups, an order by three fields - 0.7 s. A test seeds that
  workgroup, runs those trees and holds each below a budget of 5 s; another asserts from the plan of the
  statement, without a clock, that no sub-select of it is run once per task.
- **A statement that still takes too long is stopped.**
  The hub had no bound of the time of a statement: the
  rate limit counts requests.
  The statements of a request that carries `query`, `tz` or `group` run with a
  statement timeout of the database, local to the transaction of the request (10 seconds: more than ten times
  the slowest measured tree, for a workgroup ten times as large).
  A statement that is stopped is
  `413 quota_exceeded` with `detail.quota {scope: "query", limit, used}` in milliseconds - the code the hub has
  for a bound that was reached, with a new scope beside `object`, `org` and `task`; never a failure, and the
  refusal rolls the transaction back, so the connection goes back to the pool without the setting.
  The bound is
  the database's bound of one statement: a request runs several (for the list: the rows, their attention, what
  the reader holds of them), each with its own 10 seconds, and it also ends a statement that waits for a lock - while
  a migration holds one, a query that costs nothing is refused the same way; no lock timeout is set beside it.
  The agent tool ends a search with `hub_refused`, `query_too_expensive`.
  Nothing is configured: the value is a constant
  of the hub (`STATEMENT_TIMEOUT_MS`) like its other bounds.
  This timeout and the time it allows are open as a place under rule [E-87](../KONZEPT.md#e-87) until the owner decides or its repair is merged ([ADR-1191](1191-every-hub-api-call-answers-within-100-ms.md) sections 6 and 9).
- **Refusals.**
  The hub: `400 request_invalid` with the pointer of the place inside the parameter, `/tz`, `/group`,
  `/order` (an order of the tree beside the parameter `order`), `/query/order` (a counter with an order), `/before` (a
  cursor of another order); `413 quota_exceeded` of the scope `query` for a statement that was stopped.
  The parser: `too_long`, `too_deep`, `too_many`, `character`, `string_open`,
  `string_escape`, `end`, `token`, `field`, `operator`, `value`, `keyword`, `date`, each with the position of the
  character.
  The resolver and splitter: `field_unknown`, `field_ambiguous`, `operator`, `value`, `value_unknown`,
  `value_ambiguous`, `function_unknown`, `function_form`, `function_args`, `order`, `not_evaluable`, each with the
  field of its clause, except `field_unknown` and `field_ambiguous` (the name as written), `function_unknown` (the
  name as written) and `function_args` (the function).
  **What a place takes is one rule**, and `values` of
  `split.json` hold every kind of place with every kind of value the grammar can put there.
  Where a name, a code
  or a text stands - a workgroup, a topic, a person, a label, a code, a sealed text, a custom field of type text,
  single, multi or bool - every value that is no function is the text it was written as (`#12`, `2026-12-11`,
  `-7d`, `5`); a text that names nothing is `value_unknown` (for a boolean, a text that is no yes or no is
  `value`), and a table of names takes an ID as it is.
  Where a number, a task or a time stands, a value of
  another form is `value`: a number takes an integer within the bound (`number` also a handle), a task a handle or
  an ID, a time a day, an instant or a duration (a custom field of type date no instant).
  **A function is asked
  in this order, in every kind of place:** a name that is no function of the language is `function_unknown`; a
  function that stands where its form or kind is not taken - a list function for one value, a value function after
  `IN`, a function of another kind than the place takes, any function where the place takes none - is
  `function_form` with the field of the clause, never the function; arguments the function does not take, also a
  function among them, are `function_args` with the function.
  A time takes a function of a time, a person a
  function of a person, `task` after `IN` a list function of tasks; no other place takes a function.
- **No default of the hub exists on the base.**
  The filter `assignee` of the list and the counters takes a user ID
  or `none`; the defaults of the addendum of ADR-107 (its point 3: `me` for an agent or a session that names no
  assignee) are not built in the hub.
  So a request with a query gets none today, and the same query selects the same
  rows in every client of the hub (the agent tool today, the web client with WM-11).
  Whether that default applies to a request that carries a query
  once it is built is the open decision D-906-12; this package decides nothing of it and builds nothing either way.
- **Saved filters.**
  The sealed kind `filter.profile` of the organization, `{name, shared, query, deleted?}`, written
  by every member like a saved view and owned by its author.
  It holds the text, not the tree: names are resolved when
  the filter is run.
  A filter is named by its ID or its name; a member's own filter of a name wins over a shared
  one of another member (nobody keeps another from a name), and a name that only several shared filters of
  others have names none: the refusal names their IDs.
  A name of a filter is compared like the names inside a
  query - trimmed, lower case, in the normal form NFC - where a filter is looked up and where a name of the
  user's own filters must be free.
  The ciphertext limit of the kind is the one limit of
  every event kind (rule E8, 262,144 bytes; the hub has no limit per kind): the largest body the contract
  allows is computed by a test and stays far below it.
- **The agent tool.**
  `task search` (one organization or one workgroup; `--query` or `--filter`, `--tz`, `--state`,
  `--group-by`) and `task filter save|list|rename|share|delete`.
  Its count of a query with a client part is the number
  of rows matched among those scanned and says so (D-906-11, case 1), with `locked`, the number of scanned rows
  passed over because a field the query reads is locked; a text of the form of an ID names a saved filter by its ID
  only, never by a name (an ID that is no listed filter is `filter_unknown`); the list of saved filters is ordered by the
  client (case 5).
  `--group-by` takes a field under every name the query text reads it by (`project`,
  `urgency`): one table of names.
  The tool takes now once per search for what it evaluates itself, while every
  request of the search - a page of a list, the counters - is answered at the hub's own instant of that
  request: the API has no parameter for the instant, and none is added.
- **Shared vectors.**
  `contracts/vectors/query/`: `parse.json`, `split.json`, `evaluate.json`, `days.json`,
  `values.json`, `extension.json`, `letters.json` and `texts.json` (a stored text, a query over it and whether it matches: both sides in the normal form).
  The rows of `evaluate.json` are created in the hub's tests, and every case
  over hub fields must select the same rows from the hub's tables as a client selects from the rows.
  Its `clauses`
  hold one clause per pair of a field and an operator of the field lists against single values - one that
  matches, one that does not, a missing one, values of other types, a locked task, a code of a newer hub - which
  only a client evaluates; `parse.json` and `split.json` hold every refusal of the parser and of the resolver and
  splitter with its position or name.
  Tests derive the pairs and the refusals from the tables and fail when the
  files lack one, so that a second implementation can be built from the files alone.
  `values.json` holds the values at their edges with whether they are taken.
  `extension.json` holds what a later
  package registers - a field of every kind of value and a function with an argument of every kind - with the
  texts, the trees a client sends for them, and whether the hub and the contract's schema take each tree: the
  hub, the agent tool and the schema are tested against it, so a registered field or function is the same on
  all three.
- **What separates the tokens of a query**: space, tab, carriage return and line feed - nothing else.
  The
  grammar above names no white space; this settles it.
  Every other character a language calls white space (a
  no-break space, a line or paragraph separator, a form feed, a vertical tab, the separators of the C0 controls,
  a byte order mark) is no character of a query outside a string and is refused as `character` with its
  position, so that the parser of every client reads the same tokens (`parse.json` has a case for each).
  Inside
  a string every character stands, except half of a surrogate pair.
- **The characters of a query.**
  The grammar names `letter`, `digit`, `upper` and `char` and says of none what
  it is; settled so that the web parser of WM-11 and the agent tool read the same with what their languages
  bring:
  - *Normal form.*
    The text is brought into the Unicode normal form NFC before anything of it is read
    (`text.normalize("NFC")` in the browser, `unicodedata.normalize` in Python): a composed and a decomposed
    writing of a letter are one text, in a name and in a string.
    The position of a refusal counts the code
    points of the normal form; the bound of 4000 characters holds for the text as written and for its normal
    form.
    A saved filter keeps the text as it was written.
  - *`letter`* is a character of the Unicode general category L (Lu, Ll, Lt, Lm, Lo): `\p{L}` in the browser,
    `str.isalpha` in Python.
    A mark is none - one that does not compose with its letter is no character of a
    word -, nor a letter number, nor a digit of another script.
    *`digit`* is `0`-`9`, *`upper`* `A`-`Z`.
  - *`char`*, inside a string, is every character but `"` and `\`, which are written `\"` and `\\`; there is
    no other escape.
  - *Without case.*
    Keywords, field names and function names are compared in lower case by the default
    mapping of Unicode without a language (`toLowerCase()`, `str.lower()`), after the normal form - not by a
    case folding: `straße` and `STRASSE` are two names.
    Every name of the language is ASCII; the rule decides
    how a name that is none is reported.
  - *The names inside values* - of people, topics, workgroups and labels, of custom fields and of their options -
    are compared by the rule of ADR-455 section 2 (trimmed, lower case; `agent_platform.customfields.folded`)
    and, like the whole query text, in the normal form NFC (`agent_platform.queryplan.folded`).
    **A deviation
    from ADR-455 section 2, recorded here with its reason:** a query is read in NFC, so a name written in a
    query could never equal a name stored in the other writing.
    ADR-455's own uniqueness of a name stays as it
    is, without the normal form; so two names of an organization that differ only in their Unicode writing are
    two names there and one name in a query, which is refused as `value_ambiguous` (`field_ambiguous` for the
    name of a custom field) with the field or name it stands for.
  - *The version of Unicode is the runtime's - a known limit.*
    A letter is what the Unicode data of the reading
    runtime classes as general category L. The shared vectors (`contracts/vectors/query/letters.json`) fix it for
    the code points of the Basic Multilingual Plane that Unicode 3.2 assigned and whose letter status has not
    changed up to Unicode 15.0.0, the version that generated them (18 code points whose status changed are left out,
    found by comparing the two tables).
    For any other code point two runtimes with different Unicode versions can
    differ.
    That difference is a refusal against a reading, never two readings: outside a quoted string the runtime
    for which the character is no letter refuses the whole text as `character`, whatever stands around it, while the
    other reads it as part of a name or of a bare string; inside a quoted string the class of a character plays no
    part.
    So it never changes which tasks a query selects once both runtimes read it.
    The reason: the web client
    of WM-11 reads with the browser's `\p{L}` and the agent tool with Python's tables, whose Unicode versions differ and
    move, and a table of letters of our own would be a third one to keep.
    A test of the agent tool generates the
    classification again with the running interpreter and fails when a newer Unicode moves a swept code point; the
    file is then generated again and the set left out grows.
  - *The normal form across Unicode versions - a known limit of its own.*
    Two runtimes with different Unicode
    versions can also differ in the normal form of a text: beside a code point one of them does not know, in the
    order of marks and in which of them are composed with the character before them.
    The two texts are canonically
    equivalent, but different ones.
    So a comparison of such a text - a search with `~`, an `=` on a sealed text, a
    name looked up - can give different results in the two runtimes.
    Where it can bite: only between two different
    client runtimes (the agent tool and, later, the web client) that read the same data, and only for texts that
    hold code points newer than the Unicode data of the older runtime.
    Where it cannot: within one runtime a client
    compares texts in its own process and brings both sides - the text of the query and the stored text or name -
    into the normal form before it compares them (NFC, trimmed, lower case for `=`, `IN` and a name; NFKC and lower
    case for `~`), so a composed and a decomposed writing match (`contracts/vectors/query/texts.json`); and the hub
    compares no text: it holds no sealed text, and its tree carries IDs, codes of closed lists, numbers and times.
    No vector can fix this limit.
    `parse.json` holds the cases: `straße`, a decomposed `Jörg`, `İ`, the Kelvin and the Ohm sign, digits of
    other scripts, marks that compose and marks that do not, an identifier of marks only.
- **The grammar as built**, production by production (the parser, and the resolver where the meaning sits
  there).
  A deviation is recorded here with its reason; everything else is implemented as written, and a
  seeded test writes texts by walking the productions and asserts that the parser takes every one inside the
  bounds:

  - Production: `query`
    - Built: as written; the empty text is a query (every task)
  - Production: `or_expr`, `and_expr`, `not_expr`, `primary`
    - Built: as written (`NOT NOT a = 1` is no text of the grammar); bounds: 8 nested brackets, a tree 8 nodes deep, 50 clauses
  - Production: `clause`: `field compare value`
    - Built: as written
  - Production: `clause`: `field [NOT] IN (…) | list_function`
    - Built: as written; bound: 100 values
  - Production: `clause`: `field IS [NOT] EMPTY`
    - Built: as written
  - Production: `clause`: `field (~ | !~) string`
    - Built: as written since the amendment of 2026-12-12: only a `string` stands there (`title ~ 12` is the text `12`; a word with a sign, a handle and a function are refused).
      Before, any value was read
  - Production: `compare`, `order_by`
    - Built: as written; bound: 3 order fields
  - Production: `field`
    - Built: as written since the same amendment: `cf[Phase]` with a bare name as well as `cf["Phase"]` (before only quoted); `cf` in any case; `cf` without a bracket is an identifier
  - Production: `value`
    - Built: as written; where a word fits several productions the first of handle, date, duration, number, key, function, bare string (the vectors)
  - Production: `function`
    - Built: **deviates**: at most one function inside a function, and 4 arguments (above: the grammar's nesting without end has no use and no bound)
  - Production: `list_function`
    - Built: as written, with the same bounds; only after `IN` and `NOT IN` (the resolver: `function_form` elsewhere)
  - Production: `identifier`, `key`
    - Built: as written, with `letter`, `digit` and `upper` as settled above; `#` and digits is the handle of a task
  - Production: `string`
    - Built: as written; **deviates** in `bare`: a bare word that spells a keyword is refused (`keyword`) and is written in quotes - a text must not change its reading with its place
  - Production: `bare`
    - Built: as written (a sign does not start one)
  - Production: `number`
    - Built: as written; the resolver takes an integer where a field holds one
  - Production: `date`
    - Built: as written; **added**: a text of that form that is no calendar day of the years 1900 to 2999 is refused (`date`), not read as a bare string
  - Production: `duration`
    - Built: as written; the resolver takes at most five digits
  - Production: "Keywords and field names are case-insensitive"
    - Built: as written, and function names as well
  - Production: white space
    - Built: not named by the grammar: settled above

- **Switched off**, the three parameters are no parameters of the routes: the routes declare them for the feature
  (section 11), and the request pipeline refuses them before the route runs, byte for byte like a name the route
  never had - the same status and body, no audit row, whatever else the request holds.
  The kind `filter.profile` is
  refused like a kind the hub does not have - a new event of it, by the rule of the kind matrix itself (E3), so in
  the same place of the checks and with the same answer for every caller, a writer of the scope or not; and a
  read that names it in `kinds` -, so the web
  client leaves it out of the kinds it names in a read while the hub publishes the feature as off (section 11), and
  every read a client sent before this package is answered as before.
  The commands end with the refusal of section
  11.

**Built by the package WM-11a** (pull request #1991; the web client's part of WM-11 without the query in the header search, which follows as WM-11b after WM-18).
WM-11 was split by a decision of the coordinator: WM-18 (#1835), on which the header search depends, waited for its Review 2, while the other parts of WM-11 had every dependency on develop.
What it settled:

- **No route, no table, no contract, no command.**
  The web client sends the hub part of a query as the parameter `query` of `GET /v1/workgroups/{wg}/tasks`, `GET /v1/orgs/{org}/tasks/counts` and `GET /v1/me/tasks/counts`, with `tz`, as WM-10 built them; the saved filter is WM-10's kind `filter.profile`.
- **Parser, resolver, splitter, evaluator and the rule of days in the browser** (`web/src/core/query/parse.ts`, `plan.ts`, `days.ts`): the twins of `agent_platform.taskquery`, `queryplan` and `querydays`, tested against every file of `contracts/vectors/query/` but `extension.json` (which tests the hub, the agent tool and the schema) and against `contracts/query/fields.json`.
  A position counts code points of the normal form, never units of UTF-16; a sealed text is compared after Python's `str.strip`, whose white space the browser's `trim` does not share (`pythonStrip`); texts are ordered by their code points.
  A zone is read through the browser's time data (`Intl.DateTimeFormat`), and a wall time that does not exist or exists twice is read as `zoneinfo` reads it with `fold=0`.
- **The zone a query names is the one the page sends** (`core/work/zone.ts` of WM-09): the browser's zone in the hub's form, UTC otherwise.
  The browser does not check a zone against the hub's list: a name the hub does not list is refused at `/tz` and read again without `tz`, for the UTC day, as the list of WM-09 does; the counters of a list with a query do the same.
  The page remembers such a refusal (`markRefused`), and the browser part is evaluated in the zone the hub answered for (`servedZone`): the page's zone, or UTC once the hub refused it, so one query has one day.
- **The query field** (`ui/screens/tasks/QueryBar.tsx`) stands on the task overview under the filter card, only while the hub has work management on, and keeps its text in the address's fragment (`#query=`, `FRAGMENT_KEYS` of `core/calm/query.ts`) as the search text of D-796-4.
  The text names sealed names and title words, and a browser sends no fragment to the hub on a reload, a bookmark or a shared link; a saved view does not keep it.
  Its completion (`core/query/complete.ts`) offers what may stand at the caret - fields, operators, codes, names of the organization's sealed profiles, functions of the field's kind -, at most 20 at once.
  It offers them only while the field or one of its controls has the focus, so the landing page shows no list of them at rest (ADR-796, C3 and C8); after `IN` it offers the list's `(` and the functions that give a list, inside the list the values of the field; the parser and the resolver judge the text that is applied.
  Applying the query and Escape close the options, so they never cover the refusal of a query applied by Enter; the next input or move of the caret opens them again.
  A refusal names the character (counted from 1) or the field it concerns.
- **The hub part joins the list key** (`core/tasks/filters.ts`, the key `query`): with "only open tasks" the hub gets one tree, the parts of a top-level `AND` beside the open statuses, so the tree gets no level deeper.
  Only the hub decides which rows such a list holds, so a changed row is not moved into it (`hubDecides`).
- **The browser part narrows the loaded rows** (`core/tasks/overview.ts`), in the bounded scan of the page, and an `ORDER BY` orders the loaded rows by the hub's rule (`sortRows`): the overview merges the lists of several workgroups in the order of its own key, so the hub part is sent without its order.
  A row is read with what the browser opened (`core/query/search.ts`, `itemOf`), by the agent tool's rule: a `task.meta` the browser holds no key for locks every field of the ticket until a newer readable one carries it, and an event that does not verify is no event of the task.
  A newest `task.fields` the browser cannot open locks the labels and the custom field values; the list and the table name the rows a lock passed over (`query.locked`).
- **Names are those of the route's organization**: its workgroups, topics, people, labels, the statuses, resolutions and own types of work management and the custom fields of its topics; a key (`SEC-12`) is resolved by the hub to its task before the query is resolved (`core/work/keys.ts`), and a key it resolves to no task is a name the resolver does not know.
- **Saved filters** (`core/query/filters.ts`): listed (own ones and shared ones of other members, by name) in the shared `Picker`, applied, saved as a new filter (private or shared), renamed, shared or made private and deleted by the rules of the agent tool's `task filter`; a name is compared as the names inside a query are.
  Only a query the organization's names resolve now is saved, as the agent tool's `task filter save` refuses any other (`query_invalid`): the page offers "Save query as filter" only for an applied query without a refusal whose keys the hub has resolved, and a new query of a filter is checked the same way; a rename or a share keeps the stored query as it is.
- **Design acceptance.** [design-acceptance/WM-11a](../design-acceptance/WM-11a/README.md).
- **Left to WM-11b:** the query in the header search of WM-18 (`ui/shell/header`), which does not exist on develop yet.

**Built by the package WM-11b** (pull request #2056; the rest of WM-11: the query in the header search of WM-18, section 10 "Top bar": "a search, which takes a key, a title or a query").
With it WM-11 is complete: its parser against the shared vectors, the query field with completion, which sends the reader's zone, and the saved filters came with WM-11a; the query in the header search comes here.
What it settled:

- **No route, no table, no contract, no command, no new hub call.**
  The header search reads, for a query, the organization's sealed names that the query field of the task overview reads
  (`GET /v1/scopes/{scope}/events` of the kinds of topics, labels, custom fields, key prefixes, types, workflows,
  resolutions and the profiles of people and workgroups), each read shared with that field, and the key of a task a
  query writes through the resolution the field uses; it asks the hub for no task list and no count.
  These reads start only while the text is a query the parser takes (`QueryResolver`, mounted only then), also one
  without a mark, whose query option depends on them; a field at rest, a title, a key and a number read none of them.
- **A query is the fifth kind of a search text** (`classifySearch` of `core/work/search.ts`, beside empty, key, number and title): a text the parser of WM-11a takes, or a text it refuses that holds an operator of the language or one of its keywords written in capitals as a word of its own (`queryMarked`).
  Any other text the parser refuses is a title, as before; a key or a number keeps its own search.
  A text the parser takes without such a mark (`urgency is empty`, `order by urgency`, `topic in (Payments)`) may as
  well be a title, since the parser takes the keywords in lower case too: its title search stays the first option, so
  Enter does what it did before WM-11b, the query is the second option once the resolver takes it, and a text the
  resolver refuses is simply a title, never said as a refused query.
  The rule keeps a title that holds an English word such as "is", "and" or "in" a title first, and says a mistyped
  marked query as a refused query instead of searching it as a title in silence.
- **The header search leads a query on, it runs none.**
  A marked query the resolver takes with the organization's names (`useQuery` of WM-11a) is the one option, "Find the
  tasks of this query on the task overview" (an unmarked one the second, above), which leads it to the query field of the overview with the text in the fragment
  (`#query=`, `overviewQueryPath`): the overview is the one place that applies a query - its hub part with the reader's
  zone, the rest over the loaded rows, one zone for both - and the place of its saved filters, so the header shows no
  second list of tasks.
  The text never reaches a request address, a log or storage.
- **A refused marked query is said and never led on.**
  The refusal of the parser or the resolver stands in the status of the search with the character or the field it
  concerns, in the words of the query field ("This is no query: …"), the field is marked invalid, the polite live
  region of the search says it once the typing rests, and the one option is the title search of the same text, which
  may have been a title; Escape closes the listbox and nothing else.
  While the names are read or the keys a query writes are resolved, no query is offered: a query resolved before its
  names are read would be refused for a name not read yet; the title search of an unmarked text is offered at once,
  and its status counts it meanwhile.
  Names that could not be read - a failed read, or a log of the organization the browser refused, which is never
  verified - end the wait: a marked query says so and offers the title search, an unmarked text stays a title.
  So does a log not verified yet once the names are read (a failed read of the log is tried again with a pause):
  the status says that the names are still being checked, beside the title search, and the query is offered once the
  log is verified.
- **No completion in the header.**
  Section 6 puts the completion of fields, operators, values and functions on the task overview; the header search jumps, and a query is completed and changed in the query field it is led to.
- **Design acceptance.** [design-acceptance/WM-11b](../design-acceptance/WM-11b/README.md).

**Built by the package WM-25a** (pull request #2181; the first part of WM-25, the statements of the Context table it
turns for the web client: ADR-455 §6 and the filters of §5, 06-web.md §5.1a; invariant 7).

- **The table's ranges are the hub's.**
  While `work_management` is on, the ranges of the task table over the number, the creation and the last activity -
  in every mode of the task overview, which applies the table's filters to the list as well - are clauses of the
  query's hub part (`hubRangeClauses`, `withTableQuery` of `web/src/core/tasks/table.ts`), joined with the hub part of
  the query field under one `AND`; the list and the counters send them with the reader's zone (`tz`, which every list
  request names while the switch is on), so the hub evaluates a day range for the reader's day (invariant 15) and the
  counters count it.
  The browser applies them no more (`OverviewScreen.tsx`, `TableView.tsx`); a range with a problem narrows nothing at
  the hub either (`checkRange`).
  A day range (creation, last activity) goes to the hub only while the zone the requests name is the browser's own
  (`ownZone` of `web/src/core/work/zone.ts`): the zone it reports has the hub's form and the hub has not refused it.
  A browser that reports another form (`CET`: `browserZone` names UTC) or a zone the hub refused would get the hub's
  day of another zone than the times the table shows, so its day ranges stay the browser's, by the day of its own
  clock, exactly as with the switch off, and only the number range goes to the hub (`hubRangeMode`, mode `numbers`);
  a refusal is told to the page (`onRefused`), which then reads the list and the counters again without the day
  clauses.
  The counters then do not narrow by a day range, as before this package for every range the browser applies.
  While a day range goes to the hub, its days are the ones the hub takes, of the years 1900 to 2999
  (`agent_hub.tasks.days.DAY_MIN`, `DAY_MAX`; `isDay` of `web/src/core/work/days.ts`): a day outside them - also a
  partly typed year such as `0202` - is a problem of its bound (`min` or `max`), marked at the input, sent as no clause
  and refused when a view is saved (`range_invalid`), so the hub never refuses the list or the counters for a bound the
  browser took; a view or a link that carries such a bound opens with its rows and the marked problem.
  The number takes what the hub's query takes as well (a safe integer of 1 or more within `NUMBER_MAX`).
  A query field at the bounds of a hub tree (8192 characters, 8 levels, 50 clauses) that the ranges would push past
  them is sent alone, and the ranges then stay the browser's over the loaded rows (`hubRangesFit`); the bounds are
  measured on the tree the list and the counters send, with the clause of "only open tasks" the list key adds.
  A range over a sealed value - a date or integer custom field - stays the browser's (D-906-11).
  Off, every range filters the loaded rows as before and takes any calendar day (invariant 11); so does a day range the
  browser keeps.
- **The sorts are not sent yet.**
  Invariant 7 makes a sort over a value the hub holds the hub's, and the hub's order of a query part exists (WM-10).
  A page of it took over 100 ms at 100,000 tasks until #4177 repaired it (hub-call-inventory `V16`).
  The table still keeps its sorts (three descending hub orders, the rest over the loaded rows); this is the open part of WM-25 with the group counts (§5a), the new fields' columns, groups,
  history entries and import columns, and the agent tool's list.
- **No hub call is added or changed**; the ranges were measured through the served hub (hub-call-inventory `V16`):
  eleven kinds of range at 100,000 tasks in a workgroup on develop's indexes, and the list answers within 100 ms in
  every cell, the slowest request 41.3 ms; the counters with the same ranges at most 88.4 ms.
  The counters of the plain overview already pass 100 ms in single requests at 100,000 tasks (117.3 ms, V67), and this
  package sends the counters with a range's conditions on each change of a range, more requests of a kind at the
  bound; their repair, counts the hub keeps as tasks change, is a hub change of its own.
- **Design acceptance.** [design-acceptance/WM-25a](../design-acceptance/WM-25a/README.md).

### 7. Reports and dashboards

**Decision.**

- **Every report figure comes from a hub projection built from the audit rows.**
  Each change a report needs – a
  task created or closed, a change of status, sprint, points or estimate, a sprint started or completed, work
  logged – is already an audit row of the hub's chain.
  The hub keeps projections of those rows, which can be rebuilt
  from them at any time, also for the time before the package: a rebuild recomputes what the audit rows say and
  loses nothing, because the audit rows are kept.
  No second log is written (E-67).
- **The reports** are burndown and burnup of a sprint, velocity of a board, cumulative flow and created against
  resolved of a topic.
  The hub computes each series and each key figure – for a sprint or a board in the unit of the
  board – for the days of the reader (invariant 15); a client derives no figure from a series.
- **Dashboards with gadgets.**
  In the product "Dashboards" names the pages of gadgets, and the Home link that calls
  the task overview a dashboard takes the overview's name.
  No rename of the existing documents is decided: they keep
  calling the task overview the dashboard until a package that touches one changes it.
  A dashboard is a sealed object
  of its author, shareable like a view.
  Sprint health is no report: a gadget links to its place of section 4.
  A gadget
  shows a figure or a short beginning of something whose one place is elsewhere, and links to that place: the results
  of a filter, a pie chart by a field, sprint health, the tasks assigned to me, a report (open decision D-906-3).
- A gadget's figure is a hub answer; a count per value of a hub field – a pie by status or by assignee – is the
  grouped count of section 6.
  A gadget over a sealed value – the results of a query with a client part, a pie
  by a label or a custom field – is counted by the client over the bounded scan and says so (D-906-11).

**Where each datum lives.**

| Datum | Where | In clear for |
|---|---|---|
| the projections: per change the task, topic, sprint, status and category IDs, the deltas of points and time, the time | hub tables derived from the audit rows | the hub |
| a dashboard: its name, its gadgets with their titles, filters and queries | sealed events of the organization | members of the organization |

**Compatible.**
The audit rows the projections read exist for every past change of status and sprint that a release
audited; a report reaches as far back as they do.
No existing page address of the web client is removed or renamed; of
what this section decides, an existing page changes in one thing, the label of Home's link to the task overview,
behind the switch.

**Archived, not deleted.**
A dashboard is removed from the lists by a mark in a newer version of it; a projection
is a table of the class `projection` of 02-data-model.md §2.10, rebuilt from a log that is kept.

**Rejected.**
*Snapshot tables written by a daily job:* a second copy of what the audit says, wrong for every time
zone but one, empty for the past.
*Reports computed in the client from audit rows:* against E-58, and a member does
not read every audit row.
*A dashboard table at the hub:* the layout is text and choice of people; a sealed object
needs no table.

Settled by the packages WM-12 (projections and reports; their pages by WM-13) and WM-24 (dashboards) in their own
pull requests: routes and their fields, rights per route, audit and read actions, contracts, database tables and
indexes, bounds, pages and their routes, commands and options, tests.

**Built by WM-12** (amendment of this section; the contract is 03-api.md §4.6.16, the tables 02-data-model.md §2.4.13,
the contract changes `contracts/changes/WM-12.md`).

- **The projections** (`agent_hub.reports.projection`): the job `reports.project` reads the audit rows `task.create`,
  `task.close`, `task.fields`, `task.worklog`, `task.worklog_void`, `sprint.start` and `sprint.complete` in the order
  of `seq` from its cursor and keeps per task what they said last (`hub.report_task`), per topic, workgroup and quarter
  hour the tasks that entered it, those resolved in it and its tasks per status (`hub.report_topic`), per sprint,
  workgroup and quarter hour its tasks and done tasks in the three units of a board and the work logged on them
  (`hub.report_sprint_series`), per sprint and workgroup what it held at its start and its done tasks at its
  completion (`hub.report_sprint`), and per work log booked on a sprint that sprint (`hub.report_worklog`).
  It starts at `seq` 0, so the past is projected as far back as the audit rows reach.
  A void or an edit of a work log takes its seconds back from the sprint the log was booked on, at the time of the void,
  so a sprint's logged work is always the hub's sum of its unvoided logs (also after its completion).
  A move to another topic that keeps the task's own status names it in the move's audit row (`task.fields`, written by
  `agent_hub.tasks.fields.update` and for the sub-tasks by `agent_hub.workitems.task_fields`), so the audit alone
  decides the status and a rebuild keeps it.
  `agent-hub reports-reset` rebuilds them anew, one run at a time: one short durable transaction puts the cursor back
  to `seq` 0 and sets the marker `reset_at` of `hub.report_cursor`, steps of at most 5,000 rows each (`RESET_ROWS`)
  delete the derived rows, and a last durable transaction clears the marker; while it is set the job does not step,
  whatever the tables hold, so no delete step removes a row the job projected, and it logs each pass that a reset has
  begun and not ended, while the answers say `current` false (a reset stopped before its end is ended by the next run
  of the command); then the job projects the audit again in its steps beside the running hub (over the dead rows the
  reset left, until a vacuum clears them, a step and a read of `_write_series` can take over 100 ms - the figures of
  the steps after a reset are in inventory entry V-PR1834); `agent-hub rebuild-projections` leaves these tables alone, since computing them
  inside its transaction, which locks every table it rebuilds, took 145 s per 2,000,000 audit rows (tests compare the
  job's tables with one computed anew, byte for byte).
  The reset's deletion of these derived rows is no deviation from E-66: a person triggers it with this command (KONZEPT part D, E-66); no request and no job deletes there.
- **A job, not the writing transaction** - a deviation from point 3 of section 2 of 02-data-model.md, which writes a
  projection in its source row's transaction: the audit row is appended last, under the global audit lock (place 4 of
  `LOCK_ORDER`) that every audited write of the hub waits for, so a projection written there would lengthen every
  writer's hold of that lock.
  The job adds nothing to a request: no write path calls it, it takes no lock of `LOCK_ORDER`, only its own advisory
  lock, which it only tries; `seq` is given under the audit lock held to the commit, so a cursor on `seq` misses no
  committed row.
  The price is a lag of seconds; every answer names `projected_at` (the time of the job's last step) and `current`
  (false while the oldest audit row the job has not applied is over a minute old), the same for every reader and
  independent of the activity of any workgroup.
  It is no snapshot of the kind rejected above: it keeps the whole history at a quarter hour and fills the past.
  While the feature is off the job does nothing and goes on from its cursor once it is on.
- **No read while the projection is being built**: before the job first stood at the head of the audit chain, and from
  the first transaction of `agent-hub reports-reset` until it stands there again (`reached_at` null, which the reset's
  first transaction clears together with setting the marker), every report reads none of the six tables and answers at
  once `rebuilding` true, `projected_at` null, `current` false and no figures (`agent_hub.reports.view`,
  "Rebuilding").
  Two reasons: the rows a reset deletes stay in the indexes until a vacuum, and the probe of the newest row before an
  instant (`states_at`, `ORDER BY bucket DESC LIMIT 1`) steps backwards over every dead entry between that instant and
  the nearest live row - with the tables emptied, 148.0 and 158.4 ms for a page of 92 days of a reader of 4 workgroups
  in the first review's measurement of the statement at 630,720 rows of `report_topic`, so a call over 100 ms; and the
  job re-projects in the order of the audit, so until it stands at the head the days of a page may be partly projected.
  Once it stands there every probed row has been written again, so the nearest index entry of a probe is a live row
  and the dead entry of the same key the only one it steps over; inventory entry V-PR1834 holds the figures through the
  served hub over the whole window.
  The rebuild answer depends on the cursor alone, the same for every reader of the scope (invariant 2), and presents no
  figure of a projection that is being built; the alternative of a generation in the key of every row (a reset starts
  the next generation, readers and the job use the current one, the old one is deleted later) was not chosen: it
  changes every key, statement and index of the projection for figures nobody may see until the job reached the head
  anyway.
- **Days in every time zone**: a stored row is the state at the end of its quarter hour (UTC), and every offset of a
  zone in use since 1979 is a multiple of a quarter hour, so a reader's day ends at a row's bound in every zone; the
  state at a day's end is one probe of the newest row before it, whatever the length of the history and the number of
  tasks.
- **Who counts** (invariant 2): every figure counts the tasks of the workgroups the reader reads, as sprint health does;
  each series row exists per workgroup and once for all workgroups, and a report reads the latter only when the reader
  reads every workgroup of the scope - the same figures with fewer probes; the workgroups of the scope and the rows
  come from one snapshot (`REPEATABLE READ`), so a step of the job is in both or in neither.
  A page probes at most 4,000 rows (its days and one more instant, times the readable workgroups of the scope); a
  reader of more than 2,000 workgroups of a scope is answered `413 quota_exceeded`; a velocity page holds at most
  4,000 divided by the reader's workgroups of sprints, and a reader of more than 4,000 workgroups is refused alike.
- **The five reports** (`agent_hub.reports.view`), each a route of `org:member` behind the switch:
  burndown and burnup of a sprint (`GET /v1/orgs/{org}/sprints/{sprint}/reports/burndown|burnup?tz&from`, pages of at
  most 92 days of the sprint with `next_from`), velocity of a board (`GET …/boards/{board}/reports/velocity?before&limit`,
  the closed sprints newest first, 1 to 20 per page, default 7), cumulative flow and created against resolved of a topic
  (`GET …/topics/{topic}/reports/cumulative-flow|created-resolved?tz&from&to`, at most 92 days, by default the
  reader's 30 last days).
  The figures are in the board's unit as sprint health counts it (`UNIT_SQL`: points, the remaining else the original
  estimate, tasks); the burndown's ideal line falls from what the sprint held at its start to nothing at its last day;
  `committed` is what a sprint held at its start, `completed` its done tasks at its completion.
  A task "created" in a topic is one that entered it, by its creation in it or a move into it, and "resolved" one that
  reached the category `completed` in it or entered it completed: an event count, so a task that leaves a topic stays
  counted on its day there.
- **Commands of the agent tool:** `report burndown|burnup --org --sprint --from`, `report velocity --org --board
  --limit --before`, `report flow|created --org --topic --from --to` (`agent_platform.reports`), with the time zone of
  the machine.
- **Read actions:** `read.org.sprint.burndown`, `read.org.sprint.burnup`, `read.org.board.velocity`,
  `read.org.topic.cumulative_flow`, `read.org.topic.created_resolved`.
- **Not built here, with the package that owns it:** the report pages (WM-13), the report gadgets of dashboards
  (WM-24).

### 8. Automation rules

**Decision.**

- **A rule is trigger → conditions → actions, in codes and IDs, and the hub runs it.**
  A rule belongs to a topic or to
  the whole organization.
  Triggers, conditions and actions come from closed catalogs: a task created, a status or a
  field changed, all children done, a pull request of the task opened or merged, a due day reached (the UTC day,
  invariant 15); conditions over hub values; actions that move a task through its workflow, assign it, set a field,
  add a watcher, notify, or offer to start an agent.
  The three rules the order names – all sub-tasks done moves the
  parent to done, a merged pull request moves its task to done, a task in progress without an agent gets the offer –
  are ready to save.
- **A rule names no task** (section 12; open decision D-906-9): every member reads the rules.
  A condition names
  none in any form – not through a function and not as the value of a plain clause.
- **One job finds the due days, another runs the rules.**
  The job of section 9 that finds the tasks whose due day is
  reached records the event the trigger "a due day reached" consumes; the rules are run by a job of this section.
- **A condition is the hub part of a query** (section 6), judged on the task of the trigger.
  **A rule has no
  reader:** a function that resolves against a reader – the current user, what the reader watches, the reader's day
  – is not allowed in a rule; a function that resolves against stored state is, except those that take a task (the
  children of a task, the tasks linked to one), which invariant 4 keeps out of a rule.
- **The actor of a trigger** is who caused the change, and a rule may use it in a condition and as the person an
  action assigns.
  It is a value of the trigger's context that WM-14 adds to the conditions of a rule, not a function
  of the query language of section 6.
  For a change by a person it is that person.
  Amended 2026-12-31 by ADR-4749: a change by the person's agent with full access – one the person connected, or the hosted orchestrator – is the person's own change, so its actor is that person.
  A change the hub made itself – its own status paths, a pull request reported to it, a due day – has no person as its actor, nor has a change made by a session or its agent, or by a device carrying out a session's operation.
  Then a condition that asks for a person is false, and an action that names the actor does nothing.
  The person named with the act of a session's agent stays attribution in the audit and gives a rule nothing ([E-72](../KONZEPT.md#e-72), [ADR-636](636-the-agent-acts-as-the-agent-of-its-task.md)).
  For a change
  made by a rule the actor is that rule, never a person.
- **A rule acts with the rights of the person who last saved it** (an admin under the recommendation of D-906-2) and
  changes nothing that person may not write (open decision D-906-7).
  Every change a rule makes goes through the same
  hub functions a person's change goes through and is an audit row of the changed task that names the rule and the
  run.
- **A status in a rule of the whole organization is judged per topic, at run time,** against the workflow of the
  topic of the run's task: where that workflow does not have the status, the run is recorded as skipped.
  Saving the
  rule checks nothing against a topic.
- **Every run is recorded** with its rule, its task, its trigger and its outcome, also a run that changed nothing.
  A member sees the runs on the tasks that member reads.
- **Loop protection.**
  A change made by a run carries that run; the hub stops a chain of rules at a fixed depth,
  never runs a rule twice on a task within one chain, and throttles a rule that fires too often.
  Each is recorded as
  a run with that outcome.
- **The offer to start an agent.**
  The hub never starts an agent from a rule: it cannot write the prompt, and a
  start spends a subscription.
  The action records an offer on the task and notifies the person who may start; that
  person starts the agent or dismisses the offer.
- **Certain data only** (`REVIEW.md`, "An automatic write on uncertain data"): a rule reads committed hub rows.

**Where each datum lives.**

- Datum: a rule: topic, trigger, condition and action codes with IDs of statuses, types, sprints and people; the person who last saved it, whose rights it acts with
  - Where: hub table
  - In clear for: the hub
- Datum: every run with its outcome; an offer and its answer
  - Where: hub tables
  - In clear for: the hub
- Datum: a rule's name and description
  - Where: sealed event of the organization
  - In clear for: members of the organization

**Compatible.**
Without a rule nothing runs.
A rule's changes are the changes a person could make; an older client
sees them as changes of a task like any other.

**Archived, not deleted.**
A rule is disabled or archived; runs and offers are only added.

**Rejected.**
*Rules run by a client or a device:* nothing runs while no browser is open, and a device decides
nothing.
*Rules that start an agent:* above.
*The platform as the actor in every workgroup:* a person could change
through a rule what that person may not write by hand.
*A status checked when the rule is saved:* an organization rule
would be refused for every topic whose workflow differs, or silently bound to the topics of that moment.

Settled by the package WM-14 in its own pull request (the pages by WM-15): routes and their fields, rights per
route, audit and read actions, contracts, database tables and indexes, bounds, pages and their routes, commands and
options, tests.

#### Built by WM-14

Work package WM-14 built the rules - the hub with its contracts, its migration and the agent tool's side.
The contracts are `contracts/changes/WM-14.md`; the routes are 03-api.md §4.6.15, the tables 02-data-model.md §2.4.12.
What it settled beyond the decision above:

- **The rule** (`hub.automation_rule`, `agent_hub.automation.catalog` and `.store`) is trigger, condition and 1 to 10
  actions in codes and IDs, of one topic or of the whole organization.
  Triggers: `task_created`, `status_changed`, `field_changed` (one field of the registry of task fields, not the
  rank), `children_done`, `pull_opened` (a session of the task opened a pull request, `session.pr_linked`),
  `pull_merged` (`pr.outcome` `merged`), `due_reached`.
  Actions: `status` (a category or an own status), `assign` (a person, the actor or nobody), `field` (urgency, topic,
  resolution, sprint, points, the dates and the estimates), `watch`, `notify`, `offer`.
  The catalog refuses every function of a reader (`QueryFunction.reader`), every field of kind `task`, every function
  with an argument or a result of kind `task`, and a clause over `parent`, `epic`, `number` or `key` other than for a
  missing value (invariant 4).
  The three rules the order names are the templates of `GET /v1/orgs/{org}/rule-catalog`.
- **Who** (D-906-2 and D-906-7 by their recommendations): an admin of the organization saves and archives a rule
  (`PUT /v1/orgs/{org}/rules/{rule}`, `POST …/archive`) and becomes its `saved_by`; every member reads the rules.
  A save names the rule's `version` it read (`expected_version`, 0 for a new rule, as the workflows and boards do), and
  another stored version is `409 version_conflict` with the stored one and writes nothing, checked before the topic and
  the people the save names, so a stale copy is told first; a save without it is taken
  as before, for the clients of before the version (amendment of the hub follow-up of WM-14a, `contracts/changes/work-put-versions.md`).
  `POST /v1/orgs/{org}/rules/{rule}/switch` switches a rule alone under its version (required there): it keeps the
  saver and checks no person of the rule again, so a rule naming a person who left can be switched off; switched on,
  such a rule runs as the job runs it (a notice to that person reaches nobody, an assignment to that person skips the
  run, a condition whose actor is that person matches nothing).
  A rule's version ends at 1000000 (the table's check): a save or switch that would change a rule there is
  `409 conflict` `version_exhausted`, nothing audited or written.
  At every run the hub asks the saver's rights as they are then: an admin of the organization, read access to the
  task's workgroup as a member (else `no_access`, the condition not judged), write access for an action (an archived
  workgroup is read only).
  A support release gives a rule nothing (invariant 16).
  At most 200 rules of an organization are not archived and 2000 stored.
  The list `GET /v1/orgs/{org}/rules` names on every page the figures of its scope - the rules switched on, switched
  off and archived of the organization, or of a topic with the organization's, and `live`, those of the scope not
  archived, the total of its list of live rules (a reader never adds the two figures up) - and `full`, whether a new
  rule is refused for those bounds (counted over the whole organization), with `full_reason`, which bound it is
  (`live`: 200 not archived, archiving one frees a place; `stored`: 2000 in all, which archiving cannot free, also when
  both are reached), in the same statement as its rows; a page shows them as given and counts nothing of its own
  (invariant 7).
  The refusal of a new rule names the same bound with its limit and usage (`detail.quota`), decided by the same rule.
- **The job `automation.rules`** (`agent_hub.automation.engine`, every 5 seconds) reads the events from the audit
  chain, after its cursor `hub.automation_cursor`: every audit row takes the next `seq` under the audit lock, held to
  its commit, so the order of `seq` is the order of the commits and a reader up to the newest `seq` misses no row.
  The record of a due day is read through its audit row `task.due` for that reason: `hub.task_due_day.at` is the due-day
  job's clock taken before its insert, so a cursor over `at` could pass a row a slower pass committed later.
  A trigger therefore adds nothing to the write it rides on.
  A step reads at most 20 events among the next 5000 audit rows, of organizations with an enabled rule; without one
  it moves the cursor to the newest row.
- **Off and on again** (invariant 10): while the feature is off the job runs no rule and moves no cursor; its one write
  is the mark `paused` of its own cursor row, once.
  The first pass after the feature is on again moves the cursor to the newest audit row: the events of the time off are
  not run, so no rule acts late on a change made while rules were switched off.
- **Once:** every run is its own transaction: its record, the changes of its actions and their audit rows commit
  together, and the record is unique per rule, task and event (`automation_run_once`), so a pass after a crash acts
  on no run twice.
  An event is its audit row (`seq`), so no two changes are one event; a close by the fields route writes
  `task.close` and `task.fields` in one request, and its `task.close` is no event.
  A `task.fields` row that names a `status_id` with `status_kept` - the own status a move to another topic kept,
  unchanged (WM-12, section 7) - is no status change: it gives neither `status_changed` nor `field_changed` of
  `status_id`, while the move's `topic_id` is an event as always; a move whose new workflow sets another status
  names it without `status_kept` and is a status change.
  Every run's transaction takes the cursor's row first (before the locks of `LOCK_ORDER`, which no request takes), so
  two hub processes run rules one at a time and the loop protection reads every earlier run.
- **One run never holds up the others:** a transient error of the database (a deadlock, a serialization failure, a
  lock or a statement that timed out), a busy workflow or a running follow of the task's parent (`409 conflict`,
  `follow_running`: the job `workitems.follow` ends every follow `done` or `failed` within bounded steps; once it
  ended, the write is judged as any other) rolls the run back and tries it again, at most three times; after the last try the pass ends at the event and the cursor stays before
  it, so a passing fault never consumes an event - the fifth pass that ends at the same event records the run `failed`
  and moves on.
  Any other refusal of the database or the hub in an action, and a stored condition the catalog no longer takes,
  records the run `failed` at once; any other error - of an action, the loop protection, the rights, the condition,
  the task's read or the record - is deterministic and recorded `failed` in a fresh transaction.
  So no event stops the job.
- **A rule's move of a parent:** a `field` action that moves a parent to another topic leaves its sub-tasks to the
  job `workitems.follow` (section 2, inventory V39) like a person's move; the follow names the hub as its requester,
  with the rule and the run (migration `20261222223457_task_follow_requester`), never the person who saved the rule:
  a rule is no person, and that person did not act then.
  The job writes the sub-tasks' rows as hub rows with `rule_id`, `run_id` and `cause` `parent_moved`; a row with
  `cause` is no event, so no rule fires on them and nothing loops.
- **Short under the locks:** a run reads everything its actions need before its first write; the global audit lock
  and the task's row lock it then takes are held for a fixed number of statements - the fields, the watches, the offer
  and one set-based write that tells every recipient of every `notify` action once - whatever the number of actions
  and recipients (at the catalog's maxima: 10 actions, 200 watchers, figures in M-PR1837 of the hub-call inventory).
  The catalog refuses an action named twice.
- **A saved rule starts at its save:** a rule runs on events after the audit row of its last save (`since_seq`), so a
  rule saved, changed or enabled never acts on a change made before it.
- **Children done** is one event per transition "the last open child was completed" - the order's words "all
  sub-tasks completed" read as a completion, so only a completion fires and a move never does:
  - (a) the last open child of a parent is completed: fires, once, under the parent the child had at its completion;
    children completed one after another before a pass are one event (the last completion's);
  - (b) a completed child moved into a parent whose other children are all completed: does not fire - no child was
    completed;
  - (c) the last open child moved away from a parent, or made another parent's child, so that all children left are
    completed: does not fire, for the same reason;
  - (d) a child reopened and completed again: fires again, a new transition;
  - (e) the archive of a child's status, or another consequence of the hub on a child (a row naming its `cause`: a
    workflow change, a sprint completed or archived, a board archived): never fires and never hides a completion - the
    status that takes over has the same category, so no child is completed or reopened by it;
  - a child added open, or moved in open, after the last completion and before the job reads it: nothing fires, a child
    is open; a completed child moved away after its completion: nothing fires for either parent.
  One request of `PUT /v1/tasks/{task}/fields` writes one `task.fields` row, classified by what it names:
  - `status` `completed` (or an own status of that category, which the row names with its category) with `parent_id`:
    a move, case (b) or (c) - it fires for neither the parent the child left nor the one it joined;
  - `status` `completed` with any other field - `urgency`, `assignee_id`, `topic_id` of a task that is no sub-task
    (its sub-tasks follow with rows of their own that name `cause`, case (e)), `issue_type` and `type_id` within the
    level, `resolution_id`, `sprint_id`, `points`, the dates, the estimates, `rank`: a completion, case (a) or (d);
  - a request the hub refuses (another topic for a sub-task, a colour on a task that is no epic, an archived or unknown
    status) writes no row and fires nothing.
  The job judges the state at a completion where no child came, went or was completed since it: a change of the
  parent's children between the completion and the job's read leaves that completion without an event (the job reads
  every few seconds; it does not reconstruct the children of an earlier moment).
  A child that left the parent after the completion is found among the organization's next 5000 audit rows: every
  `task.fields` row that gives a task another parent names the parent it left (`from_parent_id`), so the job reads
  nothing per moved task; a move without it (a row of an earlier hub) or more rows than 5000 cannot tell, and the
  completion has no event.
  Such a completion leaves the log line `automation.children_undecided` (WARNING, its audit row and the reason
  `window` or `unnamed_move`), counted per reason; never a run record, which would tell the parent's readers that the
  organization wrote many rows, also of workgroups they cannot read (invariant 2).
  A parent and its children are in one workgroup (the trigger `hub.task_tree` refuses another), so a run on a parent
  never stands in a chain of runs on tasks of another workgroup.
- **The actor of a trigger** is the audit row's actor of kind `user`.
  Amended 2026-12-31 by ADR-4749: where the row names an agent, it is the agent's user, unless the agent acts as a session (`agent_hub.agents.store.person_of`); before, every row with an agent had no person.
  A rule's change is the hub's, and its audit rows `task.fields`, `task.close`, `task.watch` and `task.offer` name `rule_id` and `run_id`.
  Its notifications leave nobody out.
- **Loop protection:** a run caused by a rule's change is in the chain of that run one step deeper; deeper than 5 is
  `depth`, a rule that ran on the task in the chain already is `loop`, and a rule that set out to act (`done`,
  `unchanged`, `skipped`, `failed`) 100 times within an hour in the task's workgroup is `throttled`, each recorded
  without acting.
  The throttle counts per workgroup, so an outcome a reader sees on a task never depends on runs on tasks of a
  workgroup the reader cannot read (invariant 2), and runs that did not match count for nothing.
  It reads a partial index of the runs that acted (`automation_run_recent`), at most 100 of its entries.
- **The record of every run** (`hub.automation_run`): `done`, `unchanged`, `not_matched`, `skipped` (a status the
  topic's workflow does not have, a value the task does not take), `no_access`, `failed`, `depth`, `loop`,
  `throttled`.
  `GET /v1/orgs/{org}/rules/{rule}/runs?workgroup=` lists the runs on the tasks of one workgroup the caller reads as a
  member, one range of one index, whatever else the organization holds; `GET /v1/tasks/{task}/rule-runs` those on a
  task.
  The range is the index `automation_run_rule` (`rule_id`, `wg_id`, `id` DESC): the statement (`store.rule_runs_sql`)
  binds the rule by `rule_id = ANY` of a one-element array and orders by `rule_id, wg_id, id DESC`, the same rows in
  the same order; ordered by `id DESC` alone with the rule bound by `=`, the planner walked the primary key backwards
  and filtered every newer run, 204.5 ms at 500,000 runs for a workgroup whose runs are old (hub-call inventory
  `V-PR2285`, pull request #2285).
  Every page names the total of the rule's runs in that workgroup (`total`), counted in the same statement over the
  same range of that index and bounded: the count reads at most 10,001 runs, so 10,001 means more than 10,000; a page
  names it as given and counts nothing of its own (invariant 7; pull request #2407).
  The cursor of a page is a run's ID, a position the hub never looks up, so a page and its cursor tell nothing of a
  run on a task the caller cannot read (invariant 2).
- **The offer** (`hub.automation_offer`): at most one open offer per task, told to the assignee who may write the task,
  else to its owner (`task.agent_offer`); `GET /v1/tasks/{task}/offers` and `POST …/offers/{offer}/answer`
  (`taken` or `dismissed`, once, by the person it was made to; an offer made to nobody by whoever may write the task).
  An open offer whose person may no longer write the task `lapsed` when a rule makes the next offer on the task (the
  time in `answered_at`, nobody answered it): it never blocks the task's offers for good, and it is never deleted.
  The hub starts nothing: after `taken` the person starts the agent with a prompt.
- **Notification kinds** `task.agent_offer` (preference `offer`) and `automation.notice` (preference `rule`), ref
  `<rule>:<offer>` and `<rule>:<run>`.
- **The sealed kind** `rule.profile` `{name, description?}` of the organization, written by an admin.
- **The agent tool** (`agent_platform.automation`): `automation catalog|list|show|save|archive|runs`, `task rule-runs`,
  `task offers`, `task offer-answer`; `task history` names the rule and the run of a change a rule made.

### 9. Watchers, notifications, mentions, time logging and estimates

**Decision.**

- **Watchers.**
  A person watches a task by choice, and the creator, each assignee and each mentioned person watch
  it from that moment – each only while that person reads the task (invariant 2).
  Watchers are notified of the
  task's changes.
- **Notifications stay content-free:** a recipient, a kind and IDs, as today; the client composes the sentence.
  New
  kinds tell of an assignment, a status change, another change of a ticket, a mention, a due day (the UTC day,
  invariant 15), a sprint's start and end, an offer and a notice of a rule.
  The hub writes one only for a recipient
  who reads the task at that moment.
  A person's preferences per kind are stored centrally (E-50).
  A known consequence
  of the UTC day: a recipient west of UTC is told "due today" on the previous local day.
- **A kind comes with its data.**
  The mechanism – watchers, the notification of a change to the watchers, the
  preferences, and the extension point for a kind – is one; the package whose data a kind tells of adds the kind
  through it.
  One hub job finds the tasks whose due day is reached (the UTC day), sends that notification and
  records the event for the rules of section 8.
- **Mentions** are new (Context).
  A mention stands in the sealed text of a task's chat or whiteboard; the hub cannot
  find it, so the writing client names to the hub, in IDs, whom the text it has just stored mentions.
- **Time logging.**
  A person logs work on a task: when and how long, held by the hub, with a sealed note.
  A log is
  never changed: a correction voids it and adds a new one.
- **Estimates.**
  A task has an original and a remaining estimate; logging work lowers the remaining one unless the
  person says otherwise.
  The hub sums the logged time of a task and of its children.
  Units are presentation: the
  hub holds seconds.

**Where each datum lives.**

| Datum | Where | In clear for |
|---|---|---|
| who watches a task, since when and why; who was mentioned in which event; a person's notification preferences | hub tables | the hub |
| a work log: task, person, start, duration; a task's two estimates | hub tables, the task's row | the hub |
| the note of a work log | sealed event of the task's workgroup | readers of the workgroup |
| the text that holds a mention | the existing sealed chat and whiteboard events | readers of the workgroup |

**Compatible.**
The existing notification kinds and their rules are unchanged.
An older client shows a notification
of a kind it does not know as it shows any unknown kind today and writes no mention; nobody is notified twice.

**Archived, not deleted.**
A watch is ended and a work log voided; both rows stay.

**Rejected.**
*Mentions found by the hub:* it cannot read the text.
*Notification texts at the hub:* content at the
hub.
*Time as a custom field:* sealed, so no sums and no burndown by time.

Settled by the packages WM-16a (watchers, the notification mechanism with the kinds of its own data, mentions) and
WM-16b (time and estimates) in their own pull requests; the kind of a sprint's start and end by WM-07, the kind of a
due day with the due-day job by WM-09, the kind of an offer and of a rule's notice by WM-14 (the web client by WM-17
and, for the sentence of each of those kinds, by the web package of its data): routes and their fields, rights per
route, audit and read actions, contracts, database tables and indexes, bounds, pages and their routes, commands and
options, tests.

#### Built by WM-16a

Work package WM-16a built watchers, the notification mechanism with the kinds of its own data, and mentions – the hub
with its contracts, its migration and the agent tool's side.
The contracts are `contracts/changes/WM-16a.md`; the
routes, the kinds and their rules are 03-api.md §4.1 (`work_notifications`), §4.6 (the five routes) and §4.9
("Notifications of work management"); the tables are 02-data-model.md §2.1 (`user_settings`), §2.4 (`task_watcher`,
`task_mention`) and §2.6 (`notification`).
What it settled beyond the decision above:

- **Watchers** (`hub.task_watcher`, `agent_hub.watchers.store`).
  Routes: `PUT` / `DELETE /v1/tasks/{task}/watch`
  (`task:read`, the caller's own watch), `GET /v1/tasks/{task}/watchers` (`task:read`, paged, with the hub's
  `total`), `POST /v1/tasks/{task}/watchers` (`task:write`, another person).
  The creator, each assignee and each
  mentioned person watch from that moment, written in the transaction and with the actor of the act that caused it:
  a task captured by a person (`POST /v1/tasks`, also an import), a task a session captured for another person
  (`person.request`, ADR-351: its owner as the creator, the person as the assignee, nobody told `task.assigned` beside
  `task.attention`), a change of the person (`PUT /v1/tasks/{task}/fields`) and a mention.
  A person who stopped watching a task is not added again by an automatic source; watching again by choice lifts
  that.
  *Why:* otherwise a person could not leave a task they stay assigned to or keep being mentioned in.
  At most
  200 open watches per task (invariant 8): one more by choice is `413 quota_exceeded`, an automatic one is left out,
  so no act fails for it.
  Whether the caller watches is `watching` of the per-reader object (section 11).
- **Who watches and who is told is an active member with access to the task's workgroup.**
  A support person, who
  reads a released workgroup without being a member, neither watches nor is told (invariant 16: nothing is released
  to such a reader for work management).
  The list, its count and every notification take a watcher only while that
  person reads the task (invariant 2); the watch stays open and counts again when the access returns.
- **The mechanism** (`agent_hub.notifications.kinds`, `agent_hub.notifications.work`).
  A kind is an entry of the
  registry `agent_hub/<area>/notification_kinds.py:KINDS`: its preference key, the split of its content-free
  reference into the `detail` of the API, whether it collapses while unread, and its feature.
  `notify` writes the rows
  of one kind about one task for the recipients its caller names and keeps the rules for every kind: never the acting
  person, only a recipient who reads the task, not against the recipient's preference, a collapsing kind not while an
  unread row of it about the task exists, once per recipient, kind, task, reference and time, and nothing while the
  kind's feature is off (invariant 10).
  A row of a registered kind names its task and opens it.
- **The kinds of this package's data:** `task.assigned` (to the person a task was assigned to), `task.status` and
  `task.changed` (to the watchers), `task.mentioned`.
  Their reference is `<by>:<what>` – the acting person, empty
  when no person acted (the hub itself, an agent's session, a rule), then the names of the changed fields or the event
  that holds the mention.
  *An agent's session and the hub are no person:* such a change leaves nobody out.
- **What tells the watchers is read from the registry of task fields** (section 11): `TaskField.notifies`, and
  `TaskField.notify_kind` for the kind (none: `task.changed`; a field that holds a status names `task.status`).
  The
  write of the fields compares the stored values before and after it, so the package of a field – WM-02 for its
  status field, each later package for its columns – marks its entry and changes nothing in the watchers' code.
  The
  four fields of the base are marked.
  The hub's own status moves tell the watchers too: the move to `inProgress` when
  an agent starts on a prompt, and every close, whichever route, job or agent closed the task.
  A change of WM-02's
  own status `status_id` through `PUT /v1/tasks/{task}/fields` is a status change and tells `task.status`, also a move
  within one category, while a change of `resolution_id` alone tells `task.changed`; the moves of a status that goes
  or of a topic given another workflow (section 1), by the request or by the job `workflows.moves`, tell no watcher:
  they are an administrative repoint of up to 2000 tasks per step, audited per task, not a status change of a person.
- **Nobody is notified twice.**
  One write tells a person once (the new assignee `task.assigned`, every other watcher
  one row with every changed field).
  Beside the existing kinds: a person a write makes the one the task waits for is
  told by `task.attention` alone (ADR-351); the owner and the assignee of a task assigned to another person hear of
  its close by `task.reply` and get no `task.status` for it; a mention in a whiteboard entry that already reached the
  person as `whiteboard.entry` or `task.reply` tells nothing more, while an edit of the entry tells a person it newly
  mentions once and not one an earlier event of the entry mentioned already; a write that closes a task - the state
  after the write decides, not the value of one field - tells of the close and not of an assignment in the same
  write.
  The existing kinds and their rules are unchanged.
- **Preferences** are one switch per preference key of the registered kinds (`assigned`, `status`, `changed`,
  `mentioned`), stored in `hub.user_settings.work_notifications` and read and written with the person's settings
  (`GET /v1/me`, `PUT /v1/me/settings`, the existing route of section 13); a key the person never set is on.
- **Mentions** (`hub.task_mention`, `agent_hub.watchers.mentions`): `POST /v1/tasks/{task}/mentions`
  `{event_id, user_ids}` (`task:write`, 1 to 20 people) for a text the caller wrote – a prompt, or a whiteboard entry
  or edit of the task level.
  A named person who reads the task is stored once per event, watches the task and is told
  once; one who does not is answered as skipped and gets nothing.
  In the sealed text a mention is written
  `@[<name>](user:<user id>)`, the form both clients read; rendering it and the picker are WM-17's.
- **The agent tool** (`agent_platform.watchers`): `task watch`, `task unwatch`, `task watchers [--add]`,
  `task mention --event | --text`, `notifications settings [--set KEY=on|off]`.
- **How a later package adds its kind** (WM-07 a sprint's start and end, WM-09 a due day, WM-14 an offer and a
  rule's notice; the package list, section 4): it adds `notification_kinds.py` to its area with its kind and
  preference key, calls `notify` with the recipients its data names (`actor` None for a job or a rule), and enters the
  kind in the contracts as `contracts/changes/WM-16a.md` says.
  The database check of `hub.notification.kind` admits
  the kinds of this section already – `task.due`, `sprint.state`, `task.agent_offer`, `automation.notice` beside the
  four above – so that no such package rewrites the check from its own base and drops another package's kind; a
  package that needs another name writes the migration for it.
  For the same reason the migration of this package
  writes no list of its own base: it reads the kinds the check admits in the database it runs on and adds its eight,
  so a kind that a migration of another change admitted before it stays.
  A migration that still replaces the check
  with a fixed list and runs after this one must name these eight kinds in its list.
  The web client's sentence of each kind and the
  preferences page are WM-17's and the web package's of the data (the package list, section 4); until then a client
  shows these kinds as it shows any kind it does not know.
- **The watchers in the query language** (section 6; the row "WM-16a / WM-10" of the package list's section 3):
  the list function `watchedBy(user)`, registered through WM-10's extension points without a change to the query
  core - `agent_hub/watchers/query_fields.py:FUNCTIONS`, its row in `contracts/query/fields.json` and in
  `FUNCTIONS` of `agent_platform.queryplan`.
  Its argument is a person: a user ID, or `currentUser()` for the reader.
  It answers the tasks of the person's open watches, a task only while the person reads its workgroup - the rule of
  the watcher list -, and stands after `IN` and `NOT IN` of `task`; the rows carry no watches, so a client part that
  holds it is `not_evaluable`.
  *Whose watching may be asked:* anybody's, because the clause only ever selects among
  the tasks of the request, which the caller reads, and over those it tells no more than the watcher list of each
  of them (invariant 2): an unknown user, a user of another organization and a member without watches select the
  same nothing.
  Unlike `linkedTasks`, whose argument names a task, it asks for no list of the workgroups the caller
  reads, so a support person gets what the watcher lists of the released tasks tell that person.
  Its sub-select
  names no task of the row and is run once per request.
  No field of the reader's own watching is registered:
  `task IN watchedBy(currentUser())` asks the same, a field of it would need a boolean kind the query core does not
  have, and the per-reader object carries `watching` for every task of an answer.
- **Not built here, with the owner named by the package list:** the action of a rule that adds a watcher is WM-14's,
  which calls `agent_hub.watchers.store.add` with the source `rule`.

#### Built by WM-16b

Work package WM-16b built time logging and estimates - the hub with its contracts, its migration and the agent tool's
side.
The contracts are `contracts/changes/WM-16b.md`; the routes and rules are 03-api.md §4.6 (the three routes) and
§4.6.10; the tables 02-data-model.md §2.4.8.
What it settled beyond the decision above:

- **Work logs** (`hub.work_log`, `agent_hub.worklogs.store`).
  Routes: `GET /v1/tasks/{task}/worklogs` (`task:read`,
  every log, live and voided, newest first, paged, with the task's `time`), `POST /v1/tasks/{task}/worklogs`
  (`task:write`, a log with a client-chosen ID, a repetition changes nothing) and `POST …/worklogs/{worklog}/void`
  (`task:write`).
  A log is 60 to 604800 seconds and starts in the years 1900 to 2999.
  **A log is never changed and
  never deleted:** a void sets `voided_at` and `voided_by` once, and an edit is a new log that names the log it
  replaces (`replaces_id`), which the same transaction voids; a log is replaced at most once, and a voided log is
  neither voided nor replaced again (`409 conflict`, `voided`).
  The trigger `work_log_kept` refuses every other change
  for every writer, also with the switch off (invariant 10).
  At most 2000 live logs per task (`413 quota_exceeded`,
  scope `task`); an edit adds none.
- **The time spent** is the sum of a task's live logs: a voided or replaced log counts nowhere.
  It is kept on the task's row as `task.spent_seconds` by the statement triggers `work_log_spent` and
  `work_log_spent_void` (a live log that is inserted adds its seconds, its void subtracts them, once per task and
  statement, for every writer; migration `20261222131500_task_spent_seconds`, ADR-1191), so the row and the query field `time_spent` read one column instead of summing the logs per task.
  `task_row.time {original, remaining, spent}`; the hub sends the task's frame after every log, edit and
  void.
  A log is no activity of the task: `last_activity_at` stays (the one rule of the Context).
- **Estimates** are `task.estimate_seconds` and `task.remaining_seconds`, 0 to 999999999 seconds or null
  (`agent_hub.worklogs.store.ESTIMATE_MAX`, one value in the CHECKs, the contract `estimate_seconds`, the fields route
  and the agent tool; a test compares them), written by the fields route as they are - the original estimate does not
  set the remaining one.
  **The remaining estimate follows a log** (`adjust`): `auto` lowers it by the logged seconds,
  not below zero, from the remaining estimate or, while the task has none, from the original one, and not at all while
  it has neither; an edit moves it by the difference between the new and the replaced log, never above the bound;
  `set` sets it; `leave` leaves it.
  A void leaves it unless it names `remaining_seconds` (the working draft's rule, built
  as written; the difference rule of an edit keeps an edit from lowering it twice).
  *Why the bound:* nine digits stay
  within a 32-bit integer for every client and the database, and with the bounds of a log and of the live logs every sum
  stays below 2^53, so no sum overflows (a task's time spent is at most 1209600000, the sums over the 500 children of a
  parent below 6.1 × 10^11).
- **Who** (open decision D-906-2, built by its recommendation: what is more than one's own is an admin's): a person who
  may write the task logs their own work and corrects and voids their own logs; logging for another person and
  correcting or voiding another person's log need an admin of the organization who may write the task (`403
  forbidden`).
  The person of a log is an active member with access to the task's workgroup (`400 request_invalid` at
  `/user_id` for anybody else): a support person logs nothing and is logged for by nobody (invariant 16).
  An edit that names no person keeps the person of the log it replaces: an admin who corrects another person's log
  never moves that work to the admin.
- **Sums of the children** stand in the per-reader object (section 11): `time_children {original, remaining, spent}`
  over the direct children, as the progress `children` of WM-03 counts them - the estimates summed over the children
  that hold one (null when none does), the time spent over their live logs -, and `time_total`, the task's own figures
  plus those, so no client adds them up (invariant 7).
  The sums join only children of the parent's own workgroup.
- **Concurrency.**
  Every write of the time takes the task's row lock first, after the right is checked without a lock
  (`taskstate.lock_task`, which takes the audit lock right before the row, step 4 of the one order of
  `agent_hub.workitems.store.LOCK_ORDER`), and writes its audit row last; WM-16b adds no lock.
  Logs, edits, voids and the fields route's write of the estimates of one task therefore run one after the other
  (`tests/platform/hub/worklogs/test_concurrency.py`: two voids, two edits, a void beside an edit, two logs that lower
  the remaining estimate, a log beside the fields route).
  A deadlock or serialization failure the database still chooses such a transaction for (the previous hub code during a rollout) is rolled back and answered `409 conflict` with `detail.reason` `hierarchy`, the answer of `agent_hub.workitems.store.concurrent`, never a `5xx`; the request may be sent again.
  The ID of a log is unique over every task, and the insert takes a conflict as an answer (`ON CONFLICT DO NOTHING`): an ID or a replacement that a writer outside the task's row lock committed meanwhile is answered as a repetition, `409 id_conflict` or `409 conflict` `voided`, never a `5xx`.
- **Audit and history** (invariant 5): `task.worklog {worklog_id, user_id, started_at, seconds, replaces_id?,
  replaced_seconds?, remaining_before, remaining_after}` and `task.worklog_void {worklog_id, user_id, seconds,
  remaining_before, remaining_after}`; `task.fields` names the two estimates; the history trigger `task_history_time`
  keeps every overwritten estimate, whichever writer overwrites it.
- **Watchers** (section 9's "watchers are notified of the task's changes", WM-16a's mechanism): the two estimate
  fields are `notifies` without a `notify_kind` (`task.changed` with the field's name); a log, an edit and a void tell
  the watchers `task.changed` with the field names `worklogs`, and `remaining_seconds` when the remaining estimate
  changed.
  No kind is added.
- **The note** is the sealed workgroup event `task.worklog` `{note}` (1 to 500 characters; header `task` the task,
  `ref` the log's ID; written by a person with write access to the workgroup), entered in every list of kinds and at
  the switch gate (`KIND_FEATURES`).
  The newest verified event of a ref is the note; the hub never sees it.
- **The query** (section 6): the hub fields `original_estimate`, `remaining_estimate` (the list is ordered by both) and
  `time_spent` (derived from the live logs, no order), each a number of seconds; the rows carry all three.
  A client
  turns a written unit into seconds before it sends a tree (units are presentation).
- **The agent tool** (`agent_platform.worklogs`): `task log-work`, `task worklogs [--void]`, `task estimate`; it reads
  and writes `2w 3d 4h 30m` with a day of 8 hours and a week of 5 days and seals the note on its computer.
- **Not built here, with the owner named by the package list:** time tracking and estimates on the task page (WM-17),
  the unit `time` of a board (WM-07, which reads the remaining estimate, else the original one), the reports in time
  (WM-12), the table columns, groups and import columns of the fields (WM-25).

#### Built by WM-09

Work package WM-09 built the notification kind of a due day and the one due-day job beside the dates of section 5
(its amendment there); the contract is 03-api.md §4.6.13 and §4.9, the table 02-data-model.md §2.4.10.

- **The kind of a due day** is `task.due` (`agent_hub.dates.notification_kinds`, preference key `due`, reference and
  `detail.day` the due day), to the person the task is assigned to; a task without a person tells nobody.
  The kind does not collapse.
- **The one job** `dates.due` (`agent_hub.dates.due`) runs every five minutes: the open tasks whose due date is the
  current UTC day get one row of `hub.task_due_day` (task, day) each, inserted with `ON CONFLICT DO NOTHING`, and only a
  row the run inserted tells the assignee and writes the audit row `task.due {day, notified}`.
- **Once.**
  The row is the record of "once": two runs at once and a run after a crash tell every task once per due day.
  It is also the event of the rules of section 8: the trigger "a due day reached" of WM-14 builds no second job and
  reads the row through its audit row `task.due`, written in the same transaction, in the order of the audit chain
  (section 8, "Built by WM-14": the order of `at` is not the order of the commits).
- **Bounded.**
  A step records at most 200 tasks and a run at most 10 steps; what is left is done by the next run.
- **The day** is the UTC day (invariant 15): only the current one counts, so a due day that passed while the job did
  not run is not told on a later day.
  While the feature is off the job does nothing.

### 10. Navigation and visual design

**Decision.**
Layout and flow are those a Jira user knows; brand, name, logo, icons, font and artwork of Atlassian
are not used.

- **Sidebar.**
  The navigation tree of ADR-642 gains, in the category of the tasks, the topic (the word: D-906-1)
  and below an open topic its views – Board, Backlog, Timeline, Reports, Settings – as a further level; dashboards
  and the organization's configuration (workflows, issue types, automation) get their pages in the same tree.
  The
  top level of the tree does not change, and on a phone the views are the page bar of the category.
- **Top bar.**
  The header keeps holding no navigation (ADR-765) and gains two actions: a search, which takes a key,
  a title or a query, and the prominent "Create".
  This extends the list of what the header holds in decision 2 of
  ADR-765 (Context).
  The header search jumps to a task from anywhere; the title search of the task overview
  (06-web.md §5.1a) filters that page's list and stays.
  They have different jobs, and the package that builds the
  header search names the existing element in its pull request (`REVIEW.md`, "Use what already exists").
- **Create from everywhere** opens the one existing capture form, extended by the new fields and preset from where
  the person is; there is no second form.
- **The task page** keeps its tabs; its tab "Details" gets two columns on a wide screen: the content on the left –
  title, description, children with their progress, links, custom fields –, the detail column on the right – the
  status button with the transitions the hub answers, assignee, reporter (the task's owner, the person who created
  it), type, priority, labels, sprint, epic, dates, estimates and time.
  The agent's state stays visible beside the
  status.
  On a phone the columns stack.
- **Lozenges, icons, avatars.**
  A status is a lozenge in the colour of its category, built on the existing state
  label.
  Type and priority icons continue the client's own pattern of icon path data, with path data from an open
  icon set under a free licence whose licence text stands beside the drawings (`web/src/ui/work/LICENSE-Lucide.txt`);
  no icon package is added.
  The
  client draws one icon per code of the hub's list of type icons (section 2), and a code without a drawing fails its
  test, so a new code is added in both places in one pull request.
  A priority icon is one per urgency of the
  existing closed list (ADR-107); it needs no list of its own.
- **Tokens, light and dark.**
  Before this design the pages of the app had one look and no choice of a theme (they
  still have, while the switch is off).
  The colours
  become semantic tokens with a light and a dark set for every page of the app (open decision D-906-4); a person's
  choice is stored centrally, and the client follows the system until the person chooses.
  What has a look of its own
  on the base keeps it and takes no part in the theme – among it the public landing page at `/`, in the look of
  dfx.swiss ([E-42](../KONZEPT.md#e-42), 06-web.md §2.4a), the page "Claude Code" of a task, dark by rule E-43
  (Context), and toasts, tooltips and command blocks, which stay dark (06-web.md §12.3a).
  Spacing, typography and density are those of the existing design system; every list has an empty state that says
  what to do next.
- **Phone.**
  Every page works down to a phone: a board shows one column at a time, dialogs become sheets, and no
  page scrolls sideways.
- **Accessibility.**
  Every drag has a keyboard equivalent; focus is visible, every icon control has a name, moves
  and refusals are announced, contrast holds in both themes, motion respects the system setting, and nothing works
  on hover only.
- **Drag and drop shows nothing the hub has not answered.**
  While it is dragged, a card or a bar follows the
  pointer.
  After the drop it holds its drop place with a pending mark – the person's own request, on its way – until
  the hub answers, and then shows the hub's state: the new place when the hub accepted, its old place with the hub's
  refusal said in words when it refused.
  Nothing the hub has not answered is shown as settled, and no figure of the
  page – a column's count, a sprint's sum – changes before the hub's answer (`CONTRIBUTING.md`, "The frontend shows
  what the database holds").
  Motion follows the rule under "Accessibility".
  This is one behaviour for the board, the
  backlog and the timeline.
- **Keyboard shortcuts and command palette.**
  The shortcuts a Jira user knows – create, search, next and previous,
  open, the palette – come from one registry, can be switched off by the person and never fire while a field has
  the focus.
  The palette offers the actions of the focused task, the places of the tree and a jump to a key.
- **Bulk edit.**
  A person changes several chosen tasks at once from the table and the backlog.
  There is no bulk
  route: the client – the web client and the agent tool alike – sends the existing write of one task once per chosen
  task, with the same checks as a single edit.
  Each task's result is the hub's answer for that task, changed or
  refused, and is shown per task; no client forms a number of changed tasks (the size of a person's selection is no
  figure of the database).
- **Calm pages without an allow-list entry.**
  A board, a backlog and a timeline are built from the calm building
  blocks and meet C1–C15 as they open: a summary of hub figures, a bounded beginning of each list – of each column,
  each sprint, the epics – and the full list on its own sub-page (open decision D-906-5).
- **One place per view.**
  Every new page is the one place of its view and is entered into the one-place check by
  the package that builds it; a gadget, a card or a summary elsewhere links to it.

**Where each datum lives.**
A person's theme and shortcut switch are settings of the person at the hub (codes).
Nothing else of this section is stored.

**Compatible.**
No existing page address of the web client is removed or renamed, and no function of an existing
page is taken away; a status move can be refused where a topic has an own workflow (section 1).
With the switch on,
existing pages gain what sections 1 to 10 decide for them – among them the key before the title wherever a task is
named, the ticket parts of the row and the card, the query beside the simple filters, bulk edit and new columns in
the table, new fields in the capture form, the header's two actions, the new layout of the tab "Details", two
changed labels, and the theme, which follows the system for a person who has chosen nothing.
The statements of
existing documents that change are those of the Context table.
With the switch off every existing page is as today
(invariant 11).

**Archived, not deleted.**
Nothing of this section removes data.

**Rejected.**
*Dark mode for the new pages only:* two looks in one app.
*An icon package as a dependency:* weight
for a few dozen icons beside the client's own pattern.
*An allow-list entry for work surfaces:* the list only
shrinks.
*A second header row for the topic:* navigation in the header, which ADR-765 removed.

Settled by the packages WM-04 (theme), WM-06 (shared parts), WM-08 (task page), WM-18 (navigation, search,
"Create") and WM-23 (shortcuts, palette, bulk edit), and for its own page by each web package, in their own pull
requests: routes and their fields, rights per route, audit and read actions, contracts, database tables and indexes,
bounds, pages and their routes, commands and options, tests.

**Built by WM-04: the theme** (pull request #972; the specification is 06-web.md §12.3a, "Theme: light and dark").

- *The setting.*
  One column, `hub.user_settings.theme` (`system`, `light`, `dark`; default `system`; hub migration
  `20261211172650_user_theme`), a plaintext preference like the language (02-data-model.md §2.1; 04-crypto.md §7).
  `system` is the value of a person who chose nothing: the client follows the device.
  No new route: the existing
  `PUT /v1/me/settings` takes the optional field `theme` (without it the stored theme stays, so the language and
  model pages and an older client never reset it) and `GET /v1/me` answers it with the settings (03-api.md §4.1;
  `contracts/changes/WM-04.md`).
  Right: the person's own settings, as before.
  Audit: the existing action
  `settings.put`, whose detail gains `theme`; an overwritten theme stays in `hub.row_history` (invariant 5).
  Agent
  tool: `settings set --theme system|light|dark` (11-agent-access.md §8.4; agent-parity.md, row
  `settings-appearance`).
- *The switch* (section 11; invariants 10 and 11).
  While `work_management` is off, `theme` in a request is
  `400 request_invalid` with the pointer `/theme`, no answer and no audit row carries it, the web client applies no
  theme and shows no section, and `settings set --theme` ends with `work_management_off` before it writes; the
  column, its check and a value stored earlier stay as they are.
  *Addendum 2026-12-18 (owner decision):* the light and dark theme of the web client applies on every hub, whatever
  `work_management` says.
  The theme setting is read, stored and audited with the switch off as well: `GET /v1/me` answers it,
  `PUT /v1/me/settings` takes it, the audit action `settings.put` records it, the web client shows the section
  "Appearance", and `settings set --theme` of the agent tool writes it.
  Every other field of work management stays behind the switch.
- *The tokens.*
  `web/theme/tokens.ts` is the one list.
  The existing pages keep their classes: a token names the
  palette steps it stands for and takes its light value from them, so the light theme is the base look colour for
  colour and only the dark values are new.
  Solid fills under white text, marks in a status colour and light text on
  a surface that stays dark are the same in both themes and stand on a list with their reasons; a test fails for a
  colour class in the web client's sources – any colour utility of Tailwind with a step of any Tailwind scale or
  `white` or `black`, behind any variant and with any opacity – that is neither a token's nor on that list, and for a
  colour utility with a value in brackets that is not clearly no colour (a length, a number, an address, a non-colour
  type hint, a listed keyword; a variable without a type hint counts as a colour).
  The exact rule, with what the
  test reads and what it does not, is 06-web.md §12.3a.
  New parts (WM-06 and later) draw with the namespace
  `theme` (`bg-theme-surface`).
- *What keeps its look.*
  The landing page, the page "Claude Code" with its text protocol, and whatever names the
  class `theme-base` carry the light set themselves.
  While the landing page, or the page "Claude Code" in full screen,
  is shown, no look is applied to the document at all – no `data-theme` on the root, so the canvas, the root's scroll
  bar and the browser's `theme-color` are those of before the theme, also on a navigation inside the app to and from
  the page.
  Changed 2026-12-12 by pull request #1014: the page "Claude Code" stands in the app's frame by default, the
  frame keeps the person's theme and only the protocol is dark; it applies its own look to the document only in full
  screen (06-web.md §12.3a).
  Toasts, tooltips and command blocks stay dark in both themes.
- *The page.*
  The section "Appearance" of the existing page "Preferences" (`/settings/preferences`), built from the
  existing switch of a few values (`ToggleGroup`); no new page, no new route of the web client, no navigation entry.
- *Settled here because the design left it open.* (1) Before the sign-in and until the profile is read, the client
  follows the device: nobody has chosen yet as far as the client knows, and it keeps no copy of the choice in the
  browser (E-50).
  A person whose choice differs from their device therefore sees the device's look on the sign-in
  page and for the moment until `GET /v1/me` answers. (2) Before the hub's configuration is read – the start loader
  and the two blocking pages – the client cannot know the switch and applies no theme. (3) Charts read their colours
  from the tokens when they are drawn, because a canvas takes no class.
- *Calm pages* (invariant 13).
  No new page.
  The existing page "Preferences" gains one section of three buttons, a
  sentence and the answer of a save: no list, no figure, no time, no code and no ID; measured with the section, the
  page is 1292 px high at 1470 × 923 and 1492 px at 390 × 844 (C2: at most 1385 and 2532), and each button is at least
  44 px high.
  No entry of the calm guard's allow-list was added.
- *Design acceptance.*
  The pictures – light and dark, desktop and phone – are
  [design-acceptance/WM-04](../design-acceptance/WM-04/README.md).
- *Exceptions to the invariants:* none.

**Built by WM-06: the shared parts** (pull request #1078; the specification is 06-web.md §12.3a, "The shared parts
of work management").

- *What it is.*
  `web/src/core/work/` (the shared read of the per-reader object `reader.ts` with `refresh.ts`, the
  sealed names `names.ts`, what each reader sees `naming.ts` and `label.ts`, keys in text `keys.ts`, the closed
  codes `codes.ts`, the own types `types.ts`, the state of a move `dnd.ts`) and `web/src/ui/work/` (lozenge, type
  and priority icons, avatar, progress, epic badge, the part that names a task, the key link, the ticket parts of the
  existing row and card, drag and drop with "Move to …").
  No page, route, navigation entry, hub route, table or event
  kind is added; the client newly calls `GET /v1/orgs/{org}/issue-types` (the icons of own types) and
  `GET /v1/orgs/{org}/topics/{topic}/keys/{number}` (the key link) of WM-03 (agent-parity.md, row `work-parts`).
- *Where it is used now.*
  The rows and board cards of every task list, the key before the title at every kind of
  place 06-web.md §12.3a names, the key link in prompts, agent output, whiteboard entries and descriptions, and drag
  and drop in the task list grouped by status - the first place that moves a task, by its category;
  WM-20, WM-21 and WM-22 put the same behaviour on the board, the backlog and the timeline.
  The task page of WM-08 moves a task with the same behaviour: its status button and the rank arrows of its children.
- *Settled here because the design left it open.* (1) A place that names a task by its ID only - a notification in
  the center and in a toast, an audit row, a monitoring row, a session of "Who used how much" - has the row of a task
  the store does not hold read (`GET /v1/tasks/{task}` once per task and sign-in, through the client's one throttle,
  at most 50 a round), as the epic badge reads its epic, and shows the key once the row is there; until then, and for
  a task the reader cannot read, the title as the hub answers it, no key and no error.
  A place that holds the row (a list, a pull request's task) reads nothing. (2) The epic badge reads an epic the store does not hold once per
  sign-in. (3) A reader without the
  organization key sees an own type by the icon of its level: the own type's icon is a hub code (invariant 16), but
  the route that answers it is org:member, which such a reader is not. (4) No drag-and-drop library was added
  (the working draft named one): pointer events, the keyboard and a menu cover pointer, touch and keyboard in about
  400 lines, so `CONTRIBUTING.md`'s rule against a dependency where something fits holds. (5) Where the handle
  `#<number>` stands before a title, the agent's label beside it leaves its own handle out (E-70). (6) The keyboard
  focus stays with a moved item - the control the move came from, at the item's new place, after every step of the
  move; while a move waits the controls stay focusable and ignore activation; where the new place hides its items (a
  collapsed group) its own control (the header, which names the waiting item) takes the focus and keeps it after the
  hub accepted; the dismissal of a refusal the place kept while the person was away gives the focus to the item's
  handle where it is mounted, else to the place's named element (the task's row link, else the list itself with
  `tabindex=-1`), never to the page's body; a refusal brings itself into view, above a phone's bottom navigation -
  and this rule is the shared behaviour's, so WM-20, WM-21 and WM-22 inherit it. (7) The web's shared read of the per-reader object checks only
  the fields it reads and keeps every other field as it came: the object is an extension point, and a closed check
  would drop every reader (and read it again in each round) as soon as the hub answers a later package's field.
  The
  contract's `task_reader` stays closed (`additionalProperties: false`); each package that adds a field adds it there.
  (8) A place that names a task in a text through the store pulls the names and the rows of (1) itself
  (`useWorkTasksOf`) and keys its cached texts by the switch and the logs. (9) The progress bar fills only with the completed share; a begun share drawn into it made
  "0 of 1 children completed" look done.
  (10) A key link keeps the focus while it resolves and after every answer but the opened task (marked unavailable,
  not disabled), says a miss in parentheses inside the reader's sentence, and is one component in Markdown, so a
  re-read of the names keeps it; a key inside an address (path, query, fragment) is no link.
  (11) A move that waits or that the hub refused is kept in the store under its place (`useDragDrop`, `place`): a
  refusal that arrives after the person left the list is shown when the list is shown again, in whatever grouping it
  opens, and said once it is shown; a sign-out lets it go.
  A collapsed group names a row that waits there below its header.
  (12) The history names a move into an own status by that status's name through `statusLabel` (the category for a
  reader without the names).
- *The switch* (invariants 10 and 11).
  Off, and on a hub from before it, no part renders, nothing is read and every
  existing place renders as before.
- *Calm pages* (invariant 13).
  No new page; no entry of the calm guard's allow-list; the one-place check needs no
  entry, because no new view or page exists.
- *Design acceptance.* [design-acceptance/WM-06](../design-acceptance/WM-06/README.md).
- *Exceptions to the invariants:* none.

**Built by WM-08: the task page in two columns** (pull request #1395; the specification is 06-web.md §5.2e).

- *What it is.*
  The tab "Details" in two columns while the switch is on: the content on the left (description, the children with
  their progress, custom fields and labels, links, the ticket form, model, monitor, handling, milestones), the status
  button with the agent's state beside it and the detail column on the right; one column on a phone (status, content,
  details).
  The parts are `web/src/ui/screens/task/work/` (`WorkDetails`, `StatusButton`, `DetailColumn` with its
  sections `DETAIL_SECTIONS`, `fields.tsx` - type, epic and colour, key -, `ParentField`, `TaskChildren`,
  `ChildrenScreen`, `ChoiceMenu`, `useKeyLookup`, `useFieldWrite`), their reads `web/src/core/work/` (`transitions.ts`,
  `resolutions.ts`, `children.ts`, `parents.ts`, `offer.ts`).
  No hub route, table, event kind or command is added; the browser newly calls `GET /v1/tasks/{task}/transitions`,
  `GET /v1/orgs/{org}/workflows/{workflow}`, `GET /v1/orgs/{org}/resolutions`, `GET /v1/orgs/{org}/topics/{topic}/types`,
  the task list with `query` (and `order=rank` for the children) and `POST /v1/tasks/rank`, and writes the fields of
  WM-02 and WM-03 through `PUT /v1/tasks/{task}/fields` (agent-parity.md, rows `task-status`, `task-hierarchy`,
  `task-rank`).
- *The one new page* is the full list of a task's children, `/o/:org/t/:task/children`, a route of the feature: the tab
  shows the first ten children and "Show all {n} children" (calm pages C3 and C4, by the recommendation of D-906-5); it
  is entered into the one-place check and measured by the volume gate (`e2e/volume/task-children.spec.ts`, the big task
  of the data set an epic with 500 stories).
- *Settled here because the design left it open.*
  1. A move into a default status is named by its category, as the lozenge of WM-06 shows a task in it (`statusLabel`:
     the stored form of a default status is `status_id` null); the button reads the default statuses of the task's
     workflow for that, once per workflow, and names a move by its transition's sealed name before anything else.
  2. A resolution is asked for only where the hub names `resolution_required`; a move into a done status without it
     takes the built-in resolution.
  3. The parent picker asks the hub for the tasks one level above in the task's workgroup (built-in and own types of
     that level, the task itself left out), 50 a page, at most four pages, and searches the titles of what it read
     (D-906-11, case 1); a number goes to the hub's query, a key to the hub's resolution.
  4. The type, the status and the colour are keyboard menus and toggle buttons, never a native select or a radio group,
     whose arrow keys would write on every step.
  5. The children move up and down by anchor among the shown ones; the list is read again after the hub's answer and
     when the hub's count of the children changes.
  6. A key in the link form is resolved through the hub; for a reader without the organization key, and while the
     switch is off, a key is searched as any text (invariant 16).
  7. The person, the urgency and the topic keep their one form ("Edit"); the detail column shows them.
- *The switch* (invariants 10 and 11).
  Off, and on a hub from before it, the task page renders exactly as before - compared as markup against files written
  on the base (`web/tests/ui/task-page/off-markup.test.tsx`) - and nothing of this package is read; the route of the
  full list is the not-found page.
- *Calm pages* (invariant 13).
  No entry of the calm guard's allow-list; the full list uses the sub-page shell.
- *Design acceptance.* [design-acceptance/WM-08](../design-acceptance/WM-08/README.md).
- *Left to later packages:* watchers, notification preferences, time and estimates in the detail column (WM-17, built
  below), the offer of a rule (WM-15), sprint and points (WM-21), the dates (WM-22) - each a section of `DETAIL_SECTIONS`; the
  board's cards open this page (WM-20).
- *Exceptions to the invariants:* none.

**Built by WM-17: watchers, notifications, mentions and time on the task page** (the web side of sections 9 and 10).

- *What it is.*
  Two sections of `DETAIL_SECTIONS`: `WatchersField.tsx` (watch and stop watching, the hub's count and the first five watchers, adding a watcher) and `TimeField.tsx` (the hub's estimates and time spent, the sums with the children, changing the estimates, "Log time", the newest five work logs with their sealed notes, "Correct" and "Void").
  The reads and writes are `web/src/core/work/watchers.ts`, `worklogs.ts` and `preferences.ts`; the client calls the routes of WM-16a and WM-16b and adds no hub route, table or event kind.
- *The extension point of the notification kinds.*
  `web/src/core/notifications/work-kinds.ts` maps every kind of the hub's registry to its preference key and its sentence; `core/notifications/text.ts` asks it for every kind it does not render itself.
  It covers `task.assigned`, `task.status`, `task.changed`, `task.mentioned`, `task.due`, `sprint.state` and `pr.conflict_unfixable`.
  `web/tests/core/notifications/work-kinds.test.ts` reads the hub's `notification_kinds.py` modules and the contract's `notification_kind`, and fails for a kind without a sentence or a preference key without a switch.
  WM-14 and WM-15 add their kinds there.
- *The preferences.*
  The section "Notifications of tasks" of the page "Preferences" (`ui/settings/sections/work-notifications`), one switch per preference key, a section of the feature.
  From `md` the switches stand in two columns, so the page keeps to the height of a calm page (ADR-796 C2) with push devices in its list.
- *Mentions.*
  The chat's prompt offers "Mention a person" while the switch is on: the people of the verified log who read the task's workgroup (`nameable`), inserted as `@[<name>](user:<id>)`.
  The writer is left out of the picker; the hub would skip a person naming themselves.
  After the hub stored the prompt the client names them by ID (`POST /v1/tasks/{task}/mentions`) and says "Mentioned" for whom the hub took and "Not mentioned" for whom it skipped; it does not claim that a person was notified, which their preferences decide.
  Every place that shows a prompt's text - the chat, the Claude Code look, the queued prompts - and a Markdown text show a mention as `@<name>`, never its raw form or the person's ID, and a clipped prompt never cuts a mention in half.
- *The two new pages* are the full lists `/o/:org/t/:task/watchers` and `/o/:org/t/:task/worklogs`, routes of the feature, entered into the one-place check and measured by the volume gate (`e2e/volume/task-watchers.spec.ts`; the volume data give the big task 200 watchers and 250 work logs).
- *Settled here because the design left it open.*
  1. A work log's note is sealed after the hub accepted the log, so a refused log leaves no note; a note that could not be stored is said and stays in the form, to be saved again or left, and the log stands without it; a correction starts from the log and its note.
  2. A log is sent with an ID chosen once per start, length and replaced log - what the hub compares to know a
     repetition (`_same` of `worklogs/store.py`) -, so a send after a lost answer is the same log, also with another
     note or another change of the remaining estimate, which the hub answers with the stored log.
     The answer carries no mark of a repetition (`_repeated` answers the stored log and the task's time) and the log's
     `created_at` is on the hub's clock, so the form claims an earlier send only where it is certain: a resend whose
     "set" the hub did not take (a new log writes "set" in its own transaction) says that the log was already stored by
     an earlier send and names the remaining estimate; any other resend says that the log is logged and what the
     remaining estimate is now, with no word about an earlier send.
     Another start or length is a new log with a new ID.
  3. A voided log and a replaced log stay in every list, struck through and named; the replaced one reads as voided where its correction is on another page.
  4. "Correct" and "Void" are offered on a person's own live log to a writer and on every live log to an admin of the organization (D-906-2), in the row's menu (`RowMenu`), "Void" last and in red and asked in the shared confirmation dialog, since it cannot be undone (calm pages C13); the hub judges again.
  5. The add-a-watcher picker opens on request behind the button "Add a watcher" (calm pages C3/C6: the landing view
     lists nobody to choose), is a list with its own "Add" button, so its arrow keys never write, and closes by Escape
     and "Cancel" with the focus back on the button.
  6. The sentence of a due day names the hub's UTC day as it came (invariant 15).
  7. The changed fields of `task.changed` are said in words; a field the client cannot name gives the sentence without fields, never a code.
  8. The notes of a list are read for the rows it renders, and only what is new: the newest page of notes once, an
     older note by its log's ID batch after batch; a log, a void or a correction reads no page again.
     The search of the full list covers every note the store holds of the loaded logs; while a search is on, the missing
     notes of the loaded logs are read as well, and how many are still being read or could not be read is said above
     the list.
  9. A mention sent from the terminal tab's prompt is said there as in the chat ("Mentioned", "Not mentioned", or the
     failure with "Try again").
  10. A failure to name the people of a prompt is never dropped, whatever order the answers come in.
      The notice belongs to the last prompt that named people; the failure of an earlier prompt stands above it with
      its own "Try again", also when it arrives only after the later prompt was sent.
      An answer that is no failure shows nothing once a later prompt took the notice.
      At most three earlier notices stand one by one, in the order of their prompts, each keeping its place while it
      waits and after its answer.
      Beyond the bound an answered one goes; else the oldest failure moves into one folded line ("{n} earlier mentions
      could not be named to the hub"), whose one "Try again" names the people of every folded prompt again, each
      prompt its own request: an answered one leaves the fold, a failed one stays.
      Only an answered notice is ever dropped, so the page shows at most 3 + 1 lines above the last prompt's notice.
      A later prompt that names people clears the answered ones and keeps the failures, folded or not
      (`noticesBefore` and `noticesAfter` of `Mentions.tsx`).
      The fold has no cap and needs none: it gains at most one entry - the prompt's event and at most 20 people
      (`MENTION_MAX`) - per prompt the person sent that named people and whose call failed, and the person sends
      prompts one at a time.
      The notices belong to the task, not to one composer: an answer that arrives after the person left the chat or the
      terminal tab is kept, and the task's next composer shows it with its "Try again" (`useMentionNotices`); they are
      kept per task for the signed-in page load, until the page is loaded anew or the person signs out.
      So what bounds them is the prompts the person sent in this page load: no failure is lost, and the composer never
      refuses a prompt for it.
      While the switch is off they stay hidden and nothing of them is sent; once it is on again they stand as they were.
  11. One prompt names at most 20 people, the most `POST /v1/tasks/{task}/mentions` takes (`USERS_MAX`); a prompt that
      names more is not sent, and the composer says calmly how many it names and that some must go - nobody is cut
      silently.
- *The switch* (invariants 10 and 11).
  Off, and on a hub from before it, no section, no switch, no picker and no page of this package renders, and nothing of it is read or sent; a prompt renders as before.
- *Calm pages* (invariant 13).
  No entry of the calm guard's allow-list; the full lists use the sub-page shell.
- *Design acceptance.* [design-acceptance/WM-17](../design-acceptance/WM-17/README.md).
- *Reused and added:* section 13, "WM-17".
- *Exceptions to the invariants:* none.

**Built by WM-18: the navigation, the header search and "Create"** (pull request #1835; the specification is
06-web.md §12.1a; ADR-765 decision 2 amended).

- *What it is.*
  The list of topics `/o/:org/topics` (a page of the category "Tasks", navigation entry `topics`) with its full list
  `/o/:org/topics/all`; the shell of an open topic `/o/:org/topics/:topic` with the topic's views as child routes, its
  summary as the index; the topics in the sidebar from `lg` with the views of the open topic as a further level, and the
  views as the topic's page bar below `lg`; the header item `work` with the search and "Create"; type and parent in the
  one capture form.
  The parts are `web/src/ui/screens/topics/` (`TopicsScreen`, `TopicShell`, `TopicSummary`, `hooks.ts`, `context.ts`),
  `web/src/ui/work/` (`topicViews.tsx`, `SidebarTopics.tsx`, `HeaderWork.tsx`, `CreateDialog.tsx`),
  `web/src/ui/shell/header/work.tsx`, `web/src/ui/screens/tasks/CaptureWork.tsx`, `web/src/core/work/search.ts` and
  `capture.ts`.
  No hub route, table, migration, event kind or command is added and no hub call changes; the browser newly calls, in
  these places, `GET /v1/orgs/{org}/tasks/counts` with `query` (`number = n`) and `group=workgroup` and then
  `GET /v1/workgroups/{wg}/tasks` with the same `query` of the one workgroup it names (two requests at most),
  `GET /v1/orgs/{org}/topics/{topic}/keys/{number}` with `GET /v1/tasks/{task}`, and, from the capture form opened by
  "Create", `GET /v1/orgs/{org}/issue-types`, `GET /v1/orgs/{org}/topics/{topic}/types`, `POST /v1/tasks` and
  `PUT /v1/tasks/{task}/fields` (agent-parity.md, row `work-navigation`).
  The count of a number is a route of the organization's members: a reader without the organization's scope asks it
  nothing, finds a number only among the rows already read and is told calmly that the lookup is open to members.
  Two changes of the one capture form also hold with the switch off, in the capture form of the task overview and of a
  workgroup's task list: the guard against a second submit (a double click, Enter twice), and the handling of a lost
  answer - the error line says that the task may already be captured, and a changed input after it asks first ("Try
  again with the old input" / "Capture as a new task", or "Back to the form", which sends nothing).
  The guard changes no request the form sends; the handling of a lost answer holds back the new request of a changed
  input until the person answers the question, and sends the kept request as it was when the person chooses it.
  Nothing else of that form changes: a submit whose page is left goes on as on develop, at every await - also before
  its POST -, and a refusal or a lost answer after that sends nothing more; only the form of the dialog of "Create"
  stops before its POST when it went.
  A third change holds with the switch off as well, outside the capture form: the shared calm read state
  (`web/src/ui/calm/ReadState.tsx`), which the topics use, moves the focus to the heading of the page once a "Reload"
  pressed in it read successfully, never to the body - live also on the pages that already use it, the cost
  monitoring, the AI value overview, the open pull requests and the monitoring page (06-web.md §9.3); it changes no
  request and no text.
- *The extension point of the views of a topic.*
  A package that builds a view adds `web/src/ui/screens/<area>/topic-views.ts` exporting `topicViews: TopicView[]`:
  `id`, `order`, `path` (one segment; `''` is the summary; `all` is reserved), `labelKey` (area `worknav`), `Screen`
  (a `lazyScreen`), optionally `feature`.
  The router adds each view as a child of the shell with its feature as its handle, the sidebar and the page bar list
  the views whose feature is on, and a view reads its topic through `useTopicView()`.
  A path taken twice or out of form stops the app at its start.
  WM-13, WM-15, WM-19, WM-20, WM-21 and WM-22 hang their views here; WM-11 adds the query as a fourth kind of
  `SearchText` of `core/work/search.ts`; WM-21 and WM-22 add their fields to `CaptureWork.tsx` and `captureFields`.
- *Settled here because the design left it open.*
  1. The word is "Topic" / "Thema": the Context table makes the statements about a project level change only if the
     owner decides D-906-1 for a project, so this package changed neither the requirements R-2.10 and R-12.2, the
     glossary, E2E-08 nor the title of the test in `web/e2e/whiteboard.spec.ts`; a decision for a project is a change of
     the texts of the area `worknav` and of `shell.page.topics`, and of those statements.
  2. The list of topics is a page of its own as well as a section of the sidebar: the sidebar is not shown on a phone
     and on the icon rail, and the page is the one place of the list (C3: the sidebar shows eight, the landing page
     ten, the full list all).
     A topic is a sealed object: the client orders the topics by name, and the landing page's "Show all {n}" (C3, more
     than ten topics) and the full list count and search what the reader opened (D-906-11, cases 2 and 5,
     recommendation (a)); the full list orders them by name (the default) or by key prefix (C4: a search and an order).
  3. The summary of a topic is the shell's index and the view this package registers itself: the topic's name, its
     key prefix and the link to the task overview with the topic's filter, the one place of its tasks (E-61) - no
     second list of tasks.
  4. The header search jumps: a key through the hub's resolution, a title - and a key or number that found nothing -
     to the title search of the task overview, the one place that searches titles (titles are sealed, D-906-11,
     case 1).
     A number takes two requests at most, whatever the number of the reader's workgroups: the organization's count of
     the query `number = n` grouped by workgroup names the one workgroup that holds it (the number is the
     organization's, so one task holds it), and one page of that workgroup's task list names the task.
     A key or a number of no task and one of a task the reader cannot read are said with the same words (invariant 2);
     for a reader without the organization key a key is text (invariant 16).
  5. "Create" presets the workgroup and the topic of the page, never the parent: a child is added by choice, as Jira's
     "Create" does.
     Type and parent follow the capture in one write of the fields route (WM-03: `POST /v1/tasks` takes neither), so a
     refusal leaves a captured task without them; the form says so in words and "Save" writes them again without a
     second capture, as for the custom values.
     A sub-task takes its parent's topic in the form already, so the capture names the topic the hub's trigger would
     give it.
  6. The type is a native select in the form: choosing writes nothing until "Capture task", so WM-08's rule against a
     select (a field that writes on every step) does not apply; the parent is chosen in the parent picker of the task
     page, which serves both (`ParentPicker`).
  7. The list of topics, its full list and the shell of a topic read the topics (`topic.profile`) and their key
     prefixes (`topic.key`) again at every visit, side by side, as 06-web.md §12.2a asks of a page ("The page reads
     everything it shows again at every visit"), and mark when that read is back (`data-read`); the three pages are held
     to the page budget (`HELD` of `e2e/volume/page-budget.ts`, measured by `e2e/volume/topics.spec.ts` with the data
     set's 60 topics).
     Their numbers: before, none (new pages); after, measured at 7afd315 in-app on the desktop and on the phone, the
     list 17 and 43 ms, the full list 33 and 60 ms, the shell of a topic 13 and 34 ms, each request 5 to 11 ms at the
     hub (bounds 100 and 400 ms, 50 ms).
     The sidebar, which stays while pages change, reads them once per sign-in, as the capture form.
     A visit to another topic is a visit of its own and reads them again.
     A failed read is said by the calm read state (`ReadState`): its reason and "Reload", which reads anew - the failure
     goes at once and the page loads, and once a read is back the focus of "Reload" moves to the heading of the page
     that replaced it; a read of a visit that fails while topics of an earlier read are shown says so above them
     (`StaleFailure`), and the topics stay - never presented as the current state; the page is not marked read until a
     read is back.
  8. A reader whose verified log gives no right on the organization's scope - a support person of a released
     workgroup - reads no topic (invariant 16): the list and its full list show the empty state, the shell says that
     the organization has no such topic, never "loading", and the navigation entry and the sidebar section are hidden
     for that reader; a log not verified yet is still loading.
  9. Once the chosen topic's list of types is read, a chosen type it does not offer is dropped - for the Task where it
     offers one, else its first type - with a parent that no longer fits, and the form says so; the form captures only
     a type of the read list, never while it is read or after a failed read (which offers "Try again").
     The dialog of "Create" ignores Escape while a capture is on its way, a request whose answer was lost is kept or a
     captured task waits for "Save" - after a refusal nothing was captured and Escape closes it -, and "Create
     another" gives the focus to the first field of the new form.
     The focus never falls to the page's body in the dialog: while a submit runs (its fields disabled) it waits on the
     dialog's line that says the capture is being sent, and every new form - "Create another", "Start a new task", the
     answer a waiting dialog followed - takes it at its title, or at its first enabled control for a captured task,
     whose title is fixed.
     A request whose answer was lost may have captured the task: its "Cancel" first says so ("Try again" sends the
     same request, "Close anyway" closes), and the button "Create" keeps the request while the dialog is closed, one
     per organization (never offered in another, kept across a visit there), so the dialog opened again offers to
     finish it with the same task ID and the handling it was sealed with ("Start a new task" lets it go, said
     truthfully); going to another organization closes the dialog, which coming back does not open again.
     What "Create" keeps is one state machine (`CaptureDraft` of `web/src/ui/screens/tasks/CaptureForm.tsx`), driven
     by the request's own steps, whether the dialog is still open or went meanwhile (another organization, Back or
     Forward): gone before the POST - during the uniqueness check or the sealing of the request - nothing is sent and
     nothing changes; posted - the request is handed to "Create" the moment it goes (sending, a retry of a lost
     request as well); captured - the request let go
     at once, and while type and parent or custom values are still written only that is held (writing), nothing once
     they are; refused - let go; in doubt - kept (lost); a new task chosen - replaced by the new request; a write of
     type and parent or of the custom values refused or lost after the capture - kept as the captured task, so the
     dialog opened again shows the form with the task captured, the words of the failed write and "Save", as the open
     form does, never that the task may have gone through.
     Opened while the request or the writes after its capture are still on their way, the dialog says so calmly - no
     form, no retry, no "Start a new task" - until their answer is in, then offers what the answer left, and when
     nothing is left says how the last capture ended (captured, with the link to the task, or refused, with its reason).
     Each later step names its request (its task ID), and "Create" takes it only while its draft is still of that
     request, so a submit still running never writes into a draft of a newer form or of "Start a new task"; the dialog
     decides from the draft as it is now - "Start a new task" only for a lost request no submit is working on, Escape
     ignored while a request is on its way, also the retry of the form shown.
     The table test of `web/tests/ui/work/header.test.tsx` checks every one of these steps with the dialog open, gone
     and opened again at each await point of the submit: the uniqueness check, the sealing, the POST, the write of type
     and parent and the write of the custom values, and the retry of a lost request.
     "Try again with the old input" shows and writes the old title, handling, type and parent; "Capture as a new task"
     is always a new request, also for an input put back to the old one; a check of the form before the send (a unique
     value) is said in its own words, never as a lost answer.
     The question stays while its request is on its way (its buttons only marked busy), so the focus never falls to
     the body; after a lost answer the form's error line says that the task may already be captured, and a changed
     input is not sent as a new task unasked: the form asks first ("Try again with the old input" / "Capture as a new
     task"), in the dialog and in the overview's form.
     The question can always be left without a send: "Back to the form" (and Escape in the question) shows the form's
     buttons again with the focus on the field edited last (else the title), and the request stays in doubt, so
     "Cancel" asks and a changed input asks again.
     A refusal (`400`-`499`, `429` and `401 time_skew` too: the retry keeps the task ID) created nothing and asks
     nothing, whether the hub signed it or it came unsigned where the client admits that (`400`, `401`, `413`, `429`:
     answered before the hub's signature gate or by a proxy in front of it, so before the hub stored anything);
     `409 id_conflict` (the hub holds a task under that ID), an answer whose signature does not verify, a malformed
     `2xx`, no answer (status 0), a `5xx` and any other failure after the request went out stay in doubt; a failure
     before it went out (the device step of a start) created nothing (`answerInDoubt` of `web/src/core/tasks/send.ts`).
     While the question cannot send - a sub-task without its parent, the topic's types not read - it says why and its
     sending buttons are marked busy; "Close anyway" and "Back to the form" stay usable.
     A read of the topic's types that never answers keeps "Capture task" waiting: the base has no wait after which a
     hanging read is said as failed, so none is invented here.
- *The switch* (invariants 10 and 11).
  Off, and on a hub from before it, the routes are the not-found page, the navigation entry, the sidebar section and the
  header item do not render, nothing of this package is read, and the capture form shows and writes no type and parent.
  Three changes also hold with the switch off (above): the capture form's guard against a second submit, its handling
  of a lost answer, and the focus of the shared read state (`ReadState`), which moves to the page's heading after a
  successful "Reload" on the cost monitoring, AI value, open pull request and monitoring pages.
  No other change holds with the switch off: a capture form left during its submit sends as before.
- *Calm pages* (invariant 13).
  No entry of the calm guard's allow-list; the full list uses the sub-page shell and is entered into the one-place
  check; the sidebar section, the header item and the dialog load on first use (initial JS 216.1 KiB on develop, 216.5
  KiB with this package, budget 225 KiB).
- *Design acceptance.* [design-acceptance/WM-18](../design-acceptance/WM-18/README.md).
- *Reused and added:* section 13, "Reused and added by WM-18".
- *Exceptions to the invariants:* none.

**Built by WM-19a: the issue types and the resolutions of an organization** (pull request #2180; the specification is
06-web.md §12.1c).

- *What it is.*
  The first part of WM-19 ("Configuration pages"): the organization's configuration that sections 1 and 2 name for
  WM-19 and that needs no topic - the issue types of the organization and its resolutions - as two pages of the category
  "Organization" ("Sidebar": "the organization's configuration … get their pages in the same tree"), each with its full
  list: `/o/:org/settings/issue-types` (`/all`) and `/o/:org/settings/resolutions` (`/all`), routes of the feature.
  The parts are `web/src/ui/screens/work-config/` (`IssueTypesScreen`, `ResolutionsScreen`, `hooks.ts`, `parts.tsx`,
  `nav.ts`, `routes.tsx`) and `web/src/core/work/config.ts`.
  No hub route, table, migration, event kind or command is added and no hub call changes; the browser newly calls
  `PUT /v1/orgs/{org}/issue-types/{type_id}` with `…/archive` and `…/unarchive`, `PUT /v1/orgs/{org}/resolutions/{resolution}`
  with `…/archive` and `…/unarchive`, `GET /v1/orgs/{org}/resolutions?archived=true`, and writes the sealed `type.profile`
  and `resolution.profile` through `POST /v1/events` (agent-parity.md, rows `issue-types` and `workflows`).
- *What WM-19 still holds* (WM-19b and later, from the same package row): a topic's settings - its workflow with the
  mapping of a status that goes, the types it offers, its key prefix and the start of its keys -, the workflow editor,
  and a topic's boards with their quick filters and the unit they count in.
- *Settled here because the design left it open.*
  1. **WM-19 in parts.**
     The package row names five configuration areas over four sections; like WM-11 (a and b) and
     WM-16 (a and b), it is built in parts that each stand alone behind the switch, the organization's lists first
     because every topic setting and the workflow editor offer from them.
  2. **The row first, then the name**, as the agent tool's `type save` and `resolution save` write them: the hub refuses
     what it refuses (a bound, a right) before a name is sealed, a new object's ID is chosen once by the client so a
     repeated save after a lost answer is the same object, and a name that could not be stored leaves a row the page
     names in words and offers to name again - never a name without a row.
  3. **A resolution moves by its row's menu, one step at a time**, written as the positions 0, 1, … of the new order,
     only where a position changes: the hub's route sets one position, a list written without positions (all 0) gets
     distinct ones, and two writes suffice for a list that already counts up; a refused write leaves the order the hub
     holds, which the page reads and says.
     Drag and drop (WM-06) is not used here: the list is short (at most 20 live) and a menu is the keyboard way the design names for every drag.
  4. **What a page lists.**
     The landing page lists the live rows (the ones a topic and the status button offer), the
     full list every stored one with the archived ones marked; the own types are ordered by name as the agent tool
     orders sealed names, the resolutions by the hub's order, which is what every workflow offers.
  5. **The live bounds are said, not offered**: at 50 live own types and 20 live resolutions (the hub's `LIVE_TYPES`,
     `LIVE_RESOLUTIONS`) the page says the bound instead of "New …"; a restore beyond it is the hub's refusal, said in
     words.
  6. **The focus after a row left the list**: the line that says what happened takes the focus when it fell to the
     page's body, never when the person moved it elsewhere.
     A row's menu of these pages opens above its button where below it the phone's bottom navigation, the viewport or
     the scroll frame that clips it would cover its last entries and above it, 8 px from the button, it stays inside
     that frame (`opensUp` of `ui/calm/ActionGroup.tsx`; found by the end-to-end run on the short phone).
     It is an opt-in of the shared menu (`flipUp` of `ActionGroup` and `RowMenu`) that only the rows of these pages set:
     every other menu opens below as before, so nothing changes while the switch is off (invariant 11).
     The rows of a topic's settings set it as well, and since #3485 the rows of the pull requests, for the same reason on the same phone.
- *The switch* (invariants 10 and 11).
  Off, and on a hub from before it, the routes are the not-found page, the entries do not render and nothing is read; a
  reader without the organization's scope sees no entry and, at the address, that the configuration is open to members
  only (invariant 16).
- *Calm pages* (invariant 13).
  No entry of the calm guard's allow-list; the full lists use the sub-page shell, are entered into the one-place check
  and measured by the volume gate (`e2e/volume/work-config.spec.ts`; the volume data give the organization 100 own types
  and 100 resolutions, the stored bounds).
- *ADR-1191.*
  The eight routes it calls were measured through the served hub at the stored bounds: at most 11.5 ms, 0
  requests and statements over 100 ms (hub-call-inventory `M-PR2180`).
- *Design acceptance.* [design-acceptance/WM-19a](../design-acceptance/WM-19a/README.md).
- *Reused and added:* section 13, "Reused and added by WM-19a".
- *Exceptions to the invariants:* none.

**Built by WM-19b: the settings of a topic** (pull request #2182; the specification is 06-web.md §12.1e).

- *What it is.*
  The second part of WM-19: a topic's settings as the view "Settings" of the topic's shell,
  `/o/:org/topics/:topic/settings` (the last view, through the extension point of section 10, "Topic views"), with the
  full list of the topic's types `/o/:org/topics/:topic/settings/types`, routes of the feature.
  It shows the workflow the topic uses with the hub's numbers, sets and changes the topic's key prefix (the sealed
  `topic.key` with its former prefixes, section 2), says whether the numbers are started, and keeps the list of the
  types the topic offers: hide, offer, move and add, each storing the whole list.
  The parts are `web/src/ui/screens/topic-settings/` and `web/src/core/work/topic-settings.ts`.
  No hub route, table, migration, event kind or command is added and no hub call changes; the browser newly calls
  `GET /v1/orgs/{org}/topics/{topic}/work`, `GET /v1/orgs/{org}/workflows/{workflow}`,
  `GET /v1/orgs/{org}/topics/{topic}/types` and `PUT /v1/orgs/{org}/topics/{topic}/types`, and writes the sealed
  `topic.key` through `POST /v1/events` (agent-parity.md, rows `workflows` and `issue-types`).
- *What WM-19 still holds* (from the same package row, each a part of its own behind the switch):
  WM-19c, the workflow editor (statuses, transitions and their names, the archive of a status);
  WM-19d, a topic's boards with their quick filters and the unit they count in;
  and the two writes of a topic's settings this part leaves out (point 1).
- *Settled here because the design left it open.*
  1. **No write over 100 ms is offered.**
     The change of a topic's workflow (with the mapping of the statuses that go) and the start of its key numbers are
     over 100 ms at volume (hub-call inventory V-PR2182: 1,300.6 ms warm median at
     100,000 tasks; [V-PR2182-b](../hub-call-inventory/V-PR2182-b.md): 519.4 ms at 100,000 tasks, over 100 ms from about
     21,000), because each moves or numbers the topic's tasks inside its request.
     The page shows both states and offers neither; they stay the agent tool's (`topic workflow`, `topic keys-start`)
     until a hub package records the request and moves or numbers in small steps in a job, as `workitems.follow` does
     since V39.
     The archive of a status in the workflow editor moves tasks the same way, which is why WM-19c waits for the same
     repair.
     Repaired for the change of a topic's workflow and the archive of a status by #2190 (section 1, "Amendment of
     2026-12-23"; [V-PR2190-b](../hub-call-inventory/V-PR2190-b.md), which replaces V-PR2182, and
     [V-PR2190](../hub-call-inventory/V-PR2190.md)): the requests move no task, and WM-19c may offer both with the move's
     state once a volume-gate run on the CI's hardware measures them within the bound.
     The start of the key numbers (V-PR2182-b) waits for its own repair.
  2. **The topic's list starts from the default one.**
     A topic without a list of its own offers the five built-in types and every live own type; its first change stores
     that list, in that order, with the change applied, so nothing a topic offered silently goes.
     A type is not hidden when no offered entry the hub counts would remain - a built-in type or a live own type, as
     `store.offered` counts them -, because a list that offers only own types archived since offers like no list, every
     type; such a list is said in a sentence of its own.
  3. **Each action applies to the list the hub holds right before its write.**
     The hub keeps no version of a topic's list, so a list built from the page's earlier read would silently undo
     another admin's (or the agent tool's) change made since.
     Every action (hide, offer, move, add) reads the list again - and, for a topic without a list, the organization's
     issue types, whose live own types the first list starts from -, applies itself by the type, never by an old place,
     and is refused in words when the type is no longer in the list or the action no longer applies; the rows' actions
     wait until the page's read after the write answered.
     A write that lands between that read and the page's write is still lost; only a version on the hub route
     `PUT /v1/orgs/{org}/topics/{topic}/types` closes that window, a hub follow-up outside this package.
     That follow-up gave the route the list's `version` and `expected_version` (`hub.topic_type_list`, migration
     `20261223132236_topic_type_list_version`; `contracts/changes/work-put-versions.md`); the window stays open for
     this page until it sends the version it read, in a web follow-up.
  4. **The prefix as the agent tool writes it**: typed in any case and stored in capitals, the old prefix kept as the
     newest former one (at most ten), refused in words when another topic holds or held it, and a key this browser
     cannot open is refused instead of replaced (`locked`).
     The key is read as the agent tool (`taskkeys.topic_keys`) and the sidebar read it: the newest body in its contract
     wins (the two fields, former prefixes each once, `taskkeys.fits`), a newer one out of form is passed over, so the
     view, the prefixes taken and the next key written never drop a prefix that still names tasks.
     An event this browser cannot open after the last body in form makes the prefix unreadable on the page, as in the
     agent tool; the sidebar, unchanged here, takes only events it could check and shows the older prefix.
  5. **A view, not a page of the organization's tree**: a topic's settings live in the topic's page bar next to its
     other views, where its tasks are, and only an admin of the organization's scope changes them; a member reads them.
- *The switch* (invariants 10 and 11).
  Off, and on a hub from before it, the view is not offered, its address and the full list are the not-found page and
  nothing is read; a reader without the organization's scope is told that the configuration is open to members only
  (invariant 16).
  It reuses WM-19a's parts unchanged (`flipUp`, the notice line, the hold until the re-read); no shared component
  changes.
- *Calm pages* (invariant 13).
  No entry of the calm guard's allow-list; the full list uses the sub-page shell, is entered into the one-place check
  and measured by the volume gate (`e2e/volume/topic-settings.spec.ts`; the volume data give a topic a list of 55
  entries, every built-in and every live own type).
- *ADR-1191.*
  The four routes it calls were measured through the served hub at 100,000 tasks of the topic, the workflows at their
  live bounds and a list of 55 entries: at most 5.1 ms, 0 requests and statements over 100 ms (hub-call-inventory
  `M-PR2182`).
  The read of each action right before its write (point 3) is a further request of the same routes, the list
  (`GET …/topics/{topic}/types`, `M-PR2182`) and, without a list, the issue types (`M-PR2180`), each measured on its
  own; no route changes.
- *Design acceptance.* [design-acceptance/WM-19b](../design-acceptance/WM-19b/README.md).
- *Reused and added:* section 13, "Reused and added by WM-19b".
- *Exceptions to the invariants:* none.

**Built by WM-19d: the boards of a topic in its settings** (pull request #2551; the specification is 06-web.md §12.1f).

- *What it is.*
  The third part of WM-19: the section "Boards" of a topic's view "Settings" of WM-19b, with no address of its own.
  It lists the topic's live boards - the computed default board while the topic has none of its own - and lets an admin add a board, change its name, mode, swimlanes and the unit it counts in, its columns with their names, WIP limits and statuses, and its quick filters (section 3, section 4 for the unit).
  The parts are `web/src/ui/screens/topic-settings/BoardsSection.tsx` and `web/src/core/work/boards.ts`; the form of a board and of its sealed `board.profile` there is the one read of a board for every part of the web client, the status board of WM-20 included.
  No hub route, table, migration, event kind or command is added and no hub call changes; the browser newly calls `GET /v1/orgs/{org}/topics/{topic}/boards` and `PUT /v1/orgs/{org}/boards/{board}` of WM-05 and WM-07, and writes the sealed `board.profile` through `POST /v1/events` (agent-parity.md, row `boards`).
- *What WM-19 still holds* (from the same package row, behind the switch):
  WM-19c, the workflow editor, which waits for the repair of `V-PR2182` (pull request #2190, not merged);
  and the two writes of a topic's settings WM-19b leaves out (its point 1).
- *Settled here because the design left it open.*
  1. **A new board is named before its row; every other write is the hub's row first, then the name.**
     The agent tool's `board save` and the pages of WM-19a write the row first; for a new board that would leave a stored board without a readable name for every other reader whenever the name's write fails or the tab is closed in between, without bound (invariant 16: the hub cannot name it).
     So the section seals the new board's `board.profile` first and stores its row after it: until the row is stored no reader is shown the board, and from then on its name is there; a name whose row never comes names no board anyone is shown, and the hub deletes nothing.
     A new board takes an ID the client chose once, so a save repeated after a lost answer is the same board: the hub's `409 version_conflict` for its version 0 then means the first `PUT` arrived (no other writer knows the ID), and the name is not sealed twice.
     When a repeat names other settings than an unanswered `PUT` sent, the hub may hold the board with the earlier ones, which version 0 cannot change: the dialog says that the board is stored and may not hold the settings chosen now, with "Reload", never that it is added.
     A change of a stored board writes its row first and then its name, as the agent tool does; the board keeps its earlier name in between.
     When the row is stored and the column names fail, the dialog says that the columns are saved and the names are not, and closes; the section is read again, so no later save sends the version read before or drops a change.
     When the row of "Name and mode" is stored and the name fails, the dialog says that the settings are saved and the name is not, and stays with the typed name (pull request #2615): it keeps the board as the hub answered it, so saving again writes only the name and a later change of the settings is sent at the version the hub answered.
     Closed then, the dialog reads the section again, so the list and the next dialog hold the board and its version as the hub answered them; a name refused there as not readable in this browser is said with the settings saved as well.
     A save that sends nothing while an earlier change of the dialog got no answer says that the earlier save may have arrived, with "Reload", never that the board is saved: the hub may hold other settings than the dialog shows.
     A name or quick filters whose answer was lost are not sealed again: the write reads the newest profile first and seals nothing when it already holds them, so the repeat finds the first one when it arrived (pull request #2615).
  2. **A change sends the version the section read.**
     The hub's `PUT` takes `expected_version` and refuses a board that changed since with `409 version_conflict` - a board archived since as well, because its archive raises its version -; a write at an archived board's own version is refused with `409 conflict` (`archived`), which the dialog says in words of its own.
     Either way the dialog says that nothing was saved and reads the section again on "Reload", and nothing is overwritten.
     The body names every stored column (the hub refuses one that leaves a stored column out, `400` at `/columns`), and the hub raises the version with every change of a board's row, its columns, their limits and its map, so a column or a limit another writer added since the read refuses the change instead of being lost.
     A change repeated after its first `PUT` got no answer is refused for its version as well; the dialog cannot tell its own first change from another writer's, so it says that the earlier save may have arrived, never that nothing was saved.
     The sealed profile is written over its newest event read first (`changeOrgEvent`), and one this browser cannot open is never replaced.
     A sealed event carries no version the hub could check, so the client merges as far as it can (pull request #2615): the dialog keeps the profile as it opened it, and a save writes only the column names and quick filters changed in the dialog over the newest profile read at the save; every other name and filter, another writer's since the dialog opened among them, stays.
     Two writers who change the same column name or filter at once still leave the later one; quick filters of both that would pass the bound of ten are refused as a board changed meanwhile, with "Reload".
     A save of the columns that changed no column name neither reads nor seals the profile, so a failed read of it cannot be said as names not saved.
     "Name and mode" and the quick filters close without a notice when there is nothing to write; the columns' dialog sends its `PUT` with every save and says the columns saved.
     The column names and quick filters a dialog offers follow the profile as it opened, the same its save writes over; a name is counted in characters (code points) as its contract counts them.
  3. **The statuses come from the hub's answers.**
     A new board starts with one column per status the topic's boards show - the computed default board's columns, or a live stored board's columns and its unmapped statuses -, the first ten; the section reads no workflow for them and orders nothing of its own.
  4. **No write over 100 ms is offered.**
     The change of a Scrum board to Kanban settles its planned sprints inside the request and is the one case of the route measured over 100 ms (hub-call inventory [V40](../hub-call-inventory/P-PR4525.md), 136.8 ms in 1 of 1,000 requests of runs 4 and 5); the archive of a board settles them too ([V31](../hub-call-inventory/V31.md)).
     The section offers neither and says that they stay the agent tool's (`board save --mode`, `board archive`, `board unarchive`); the change of a Kanban board to Scrum, measured at 21.9 ms at most in run 8 of V31, is offered.
  5. **Column names and quick filters belong to the board's name.**
     The contract of `board.profile` requires a name, so a board without a profile is named first, and a board whose profile cannot be opened here keeps its name, its column names and its filters unchanged.
     A quick filter is checked with the client's query parser (WM-11) and refused with an order, which the board's view does not take.
  6. **A section with a read of its own**: a failure of the boards' read is said in the section with "Reload", and the workflow, the key and the types of the view stay.
- *The switch* (invariants 10 and 11).
  The section is part of the view of WM-19b: with `work_management` off (`src/agent_hub/features.json`) and on a hub from before it nothing of it is offered or read; a reader without the organization's scope reads nothing (invariant 16).
- *Calm pages* (invariant 13).
  No entry of the calm guard's allow-list; at most ten live boards are listed (`OverviewList`), and the dialogs' lists are bounded by the hub (ten live columns, 30 live statuses, ten quick filters), entered into the list-markup check with their bounds.
- *ADR-1191.*
  `GET /v1/orgs/{org}/topics/{topic}/boards` is measured as a request only on a small test database (hub-call inventory `P-PR2817`; its store function 0.4 ms at most in-process, `M-PR2332`).
  `PUT /v1/orgs/{org}/boards/{board}` is the violation `V40`, whose cases of columns, swimlane and unit are not measured.
  `GET /v1/scopes/{scope_id}/events` (the profiles read to the start, and the newest profile before a write) and `POST /v1/events` are open (section 5, `M-PR2241`).
  This part records no measurement of its own and raises no limit; the gaps stay named in the inventory.
- *Design acceptance* (rule 8 of the package list): `docs/platform/design-acceptance/WM-19d/`, nine screens, each light and dark on the desktop and the phone, taken by `web/e2e/topic-settings.spec.ts` against the hub test server.
  They are the section with the computed default board and with two boards, a new board, a board's name and mode, a change refused for a board changed meanwhile, the columns, the quick filters, a refused filter and the quick filters of a board without a name.
  Its README names the decision of section 10 each shows.
  A board whose name this browser cannot open is not pictured: the suite cannot make one (the hub signs its answers and takes an event only in the current epoch), so that state is shown and tested by the web client's tests; the README says so.
- *Reused and added:* section 13, "Reused and added by WM-19d".
- *Exceptions to the invariants:* none.

**Built by WM-15a: the automation rules in the web client** (pull request #2241; the specification is 06-web.md
§12.1g).

- *What it is.*
  The first part of WM-15 (section 8): the rules of the organization on the page "Automation" of the category
  "Organization", `/o/:org/settings/automation`, with its full list; a topic's view "Automation"
  `/o/:org/topics/:topic/automation` (through the extension point of section 10, "Topic views") with its full list; and
  the page of one rule `/o/:org/settings/automation/rules/:rule` with the full list of its runs, routes of the feature.
  It shows a rule in words, saves one of the catalog's ready rules with its sealed name and description, changes the
  name and description, archives a rule, and lists its runs on the tasks of a workgroup the reader reads; it does not
  switch a rule off and on (point 1).
  The parts are `web/src/ui/screens/automation/`, `web/src/core/work/automation.ts` and `web/src/core/work/rule-text.ts`.
  No hub route, table, migration, event kind, command or statement is added or changed here (the runs of a rule need
  #2285, point 6, and the figures of a list #2323, point 7), and the browser newly calls the routes of WM-14 `GET /v1/orgs/{org}/rules`, `GET`, `PUT /v1/orgs/{org}/rules/{rule}`, `POST …/archive`,
  `GET /v1/orgs/{org}/rule-catalog` and `GET …/rules/{rule}/runs`, and writes the sealed `rule.profile` through
  `POST /v1/events` (agent-parity.md, row `automation-rules`; the row `automation-task` stays WM-15b's).
- *What WM-15 still holds* (from the same package row, WM-15b and WM-15c, behind the switch):
  the editor of a rule's trigger, condition (as a query of section 6, edited with the query field of WM-11) and actions,
  with the people, statuses, topics and fields they name; the runs of the rules and the offer to start an agent on the
  task page, with "Start an agent" and "Dismiss".
  The sentences and the preference entries of the notification kinds `task.agent_offer` and `automation.notice` are not among them: WM-14 entered them into the registry of WM-17 (`web/src/core/notifications/work-kinds.ts:173`, `:182`), as WM-15b found.
  Until then the agent tool changes what a rule does (`automation save`) and answers an offer (`task offer-answer`).
  The rest is split in two: WM-15b, the runs and the offer on the task page, and WM-15c, the rule editor.
  The coordinator's decisions for them under the owner's standing rules (2026-12-23):
  1. the rule editor waits for the version of `PUT /v1/orgs/{org}/rules/{rule}` (#2277), so that follow-up comes first;
  2. the sprint field stays out of the editor until V31 is repaired; a rule that already names sprints shows them read
     only;
  3. no "taken" without starting an agent there: the task page offers "Start an agent" and "Dismiss" only;
  4. a rule of the whole organization offers the status categories only, a topic's rule the statuses of its topic's
     workflow.
- *Settled here because the design left it open.*
  1. **The page writes no stored rule whole, so it offers no switch yet.**
     `PUT /v1/orgs/{org}/rules/{rule}` replaces a rule whole and takes no version, so a switch sent that way - even one
     that reads the rule right before its write - loses another admin's save landing between that read and the write.
     The coordinator's decision of 2026-12-24 (Review 2 of #2241): WM-15a does not expose the switch; it comes in the
     pull request that adopts the version after #2277 (`POST …/rules/{rule}/switch` with `expected_version`).
     Until then the agent tool switches a rule (`automation save --disabled`), and the page says so.
     The page's one other write of a rule's row is the save of a new rule under the ID the client chose once: it reads
     that ID first and sends the `PUT` only when the organization holds no rule of it (`404`), so a save repeated after a
     lost answer never replaces the rule its first save stored, which another admin may have changed since
     (`createRule`); nobody else knows that ID before the hub stored it.
     After a creation without an answer the dialog holds the submission (nothing of it can be changed, only "Try again"
     or close), and the repeat goes on only when the stored rule is exactly that submission (`holdsSpec`): one another
     admin changed or archived since gets no name and no announcement, the dialog says so and links it (the
     coordinator's decision of 2026-12-24, Review 2 of #2241 at 208dcff7).
     A name sent again after it failed reads the stored rule again first and is written only while that rule is exactly
     the one its creation stored (`recheckRule`, never a `PUT`); one changed or archived since is told the same way and
     gets no name (Review 2 of #2241 at bd67aa60).
     The dialog of a stored rule's name writes only the name it announces, so a name sent again there needs no such
     read: the first try reads nothing either, and both are bound by the newest event of the name (`changeOrgEvent`).
  2. **A new rule is one of the ready rules.**
     The dialog offers the catalog's templates (section 8: all sub-tasks done moves the parent to done, a merged pull
     request moves its task to done, a task in progress without an agent gets the offer), for the whole organization on
     its page and for the topic on a topic's view; a rule of another shape is the editor's of WM-15c.
     The rule is stored under an ID the client chose once and its name after it, as the agent tool writes them, so a
     repeated save after a lost answer is the same rule, and a rule whose name failed stays and is named again.
  3. **A condition is shown as text of the query language** (`conditionText`): the hub's `query_node` with its fields, the
     operators in capitals and the values as bare words or quoted, an ID by the name the reader knows (a topic, a person,
     a workflow status, a resolution, an own type) or "(not known here)", never an ID (rule E-19).
     The text is shown only; the editor of WM-15c parses what a person types.
  4. **The runs of one workgroup at a time.**
     The hub lists a rule's runs per workgroup the caller reads (invariant 2); the page reads the reader's first
     workgroup, offers the others as a choice kept in the address, and its full list reads page by page.
     A run's task is named by its key and title where the store holds its row, else "Task", always as the link.
  5. **Sentences with a person name it after a colon** ("Tell this person: Ada."), and the person who caused the change
     has sentences of its own, so a name that is not known yet still makes a whole sentence in both languages.
  6. **The runs of a workgroup read the range of their index.**
     Measured through the served hub at 500,000 runs, the runs of a rule for a workgroup whose runs are older than most
     of the table took 204.5 ms: ordered by `id DESC` alone, the planner walked the primary key backwards and filtered
     every newer run.
     The page offers that workgroup, so it needs the repair of that statement, which is a pull request of its own
     (#2285, hub-call inventory `V-PR2285`; REVIEW.md and ADR-1191 section 6): it binds the rule by `rule_id = ANY` of a
     one-element array and orders by the columns of `automation_run_rule`, the same rows in the same order.
     #2285 is merged first; without it the runs request of the rule page takes about 200 ms for a workgroup whose runs
     are old.
  7. **The figures of a list are the hub's** (invariant 7).
     The landing page of rules shows the two figures of the live state - how many rules of its scope are switched on
     and off -, and the archived rules are reached through the full list; it says which bound of the organization
     refuses a new rule, only as the hub answers them (`figures`, `full` and `full_reason` of
     `GET /v1/orgs/{org}/rules`): archiving frees a place only at the bound of the rules that are not archived (`live`),
     at the bound of all stored rules (`stored`) no new rule can be added, and a hub of before the reason is said
     without one.
     Where the hub names no figure, none is shown.
     The way to the full list, which also lists the archived rules, is the shared overview's "Show all {n}" (C3) with
     the hub's number of the scope's live rules (`figures.live`) when it is more than ten, and "All rules, the archived
     ones too" when it is ten or fewer; a hub of before that number gets the link without a number, since the page
     counts none of its own and never adds the two figures up.
     The hub's answer is a pull request of its own (#2323, hub-call inventory `M-PR2323`), merged first; until then the
     page shows no figure, no bound and no number of the full list.
  8. **A rule's actions are the shared action group** (C13): the name and description in its menu, the archive in its
     destructive group, with its confirmation, and no action beside the menu; every action, the name too, waits for a
     write and its re-read, and an open dialog closes when the rule is held or no longer editable.
     An archive the hub confirmed - its answer - holds also when the re-read fails: the rule is shown archived and offers
     no action.
  9. **A long description is a bounded preview** (C2): one line of at most 160 characters is shown as it is, a longer or
     several-line description as its first 160 characters on one line with the whole text closed until it is asked
     for, the pattern of the conversation page's preview (`previewOf`).
     A condition is bounded the same way: each of its sentences of at most 160 characters as it is, a longer one as its
     first 160 characters with "…", and the whole condition closed under "Show the whole condition" until it is asked
     for, since a query of up to 50 clauses of up to 100 values each, a topic by its name, can pass 10,000 characters
     (`MAX_LEAVES`, `MAX_VALUES` of `agent_hub.tasks.query`).
  10. **The full list of the runs names the hub's total** (C3, invariant 7): "Show all {n}" with the bounded `total` of
      the runs answer (#2407), "more than 10,000" past its bound, and the link without a number only from a hub of
      before it.
      The rule's page shows the first five runs (`RUNS_SHOWN`), as many as the task page (`TASK_RUNS_SHOWN`), and links
      the full list once the hub holds more than five: with ten runs of two lines each, the page of a rule with a long
      description was 1,704 px high on the desktop, over the 1,385 px of a calm page (C2; volume gate, #2578).
  11. **A full list of rules shows one row per rule.**
      The hub answers the live and the archived rules in two requests; a rule archived between them is in both, and its archived row wins, and when the hub's figures of the
      two answers differ the list reads both once more, never more than once.
      When the figures of that second pair differ again, a rule changed its state between those reads too, so neither
      pair is the complete list: the page shows none and says that the rules changed while they were read, with
      "Reload" (the calm read state); a hub that names no figures cannot show such a change.
  12. **Every write reads the runs again** with the rule (06-web.md §12.1g "The reads"): a rename and an archive count as a
      write of the page, and the runs of the chosen workgroup are read afresh, so a run the rule made meanwhile is shown.
      The runs read before stay shown while they are read again, and a failed re-read is said above them with "Reload";
      they are never kept for another workgroup or for a later visit of the same one.
  13. **Every name a page shows is read at every visit** (CONTRIBUTING.md "The frontend shows what the database holds",
      06-web.md §12.2a): the topics' on the lists; on the rule's page the topics', the key prefixes, the workflows'
      statuses and own types', the resolutions' and the members' and workgroups' (who saved it, a person a condition or an
      action names, the key of a run's task, the choice of the workgroup); the members' and workgroups' and the key
      prefixes on the full list of runs.
      Each is read again beside the page's own read and after every write, as the topics' pages read theirs (`readTopics`,
      `readTopicKeys`), never once per sign-in (`useDirectory` pulls the members' and workgroups' names once).
      Only a reader of the organization's scope reads them (invariant 16); a failed name read is said above the page with
      "Reload", and the page keeps what it shows, with its words for a name not known here.
  14. **Every read of a page starts at once, side by side** (06-web.md §12.2a): the rule's page starts the rule, its names
      and the runs of the chosen workgroup together, never the runs after the rule; the full list of runs says a failed
      read of the rule with "Reload" while the runs, read on their own, stay.
      Every loading read, failed read and failed further page of the three pages is said by the calm read state
      (`ReadState`, `StaleFailure`), whose "Reload" hands the focus to the page's heading when the failure goes.
  15. **"New rule" waits for the list's read** (06-web.md §12.1g): it is offered to an admin while the list read last has
      room, and waits while the list is read again - after a save the list shown is the one before it, which may have had
      room for the rule just saved.
      A catalog that answers once a new rule is no longer permitted (the organization is full, the reader lost the
      right) opens nothing, and a dialog not submitted yet closes then; a submitted one stays, so a creation that may be
      stored is recovered as before.
      A catalog that could not be read is the calm read state with "Reload", and one without a ready rule a line of its
      own; both go with the next read of the catalog, never a notice that stays after a read opened the dialog.
  16. **A lost scope leaves nothing behind** (invariant 16, 06-web.md §12.1g "The switch"): a reader who loses the
      organization's scope after a read is told that the configuration is not open, and no row, further page, run or
      sealed name in a heading stays; a submitted "New rule" dialog stays as submitted, nothing in it can be changed,
      and it sends no further request while the reader lacks the scope or the admin right.
      The access is asked as each request of a save is sent - the creation's read and `PUT`, the name's read and its
      event after its sealing - by a client handed to the shared writer that refuses a request once it is gone
      (`createRule`, `writeRuleProfile` with `allowed`, `guardedClient`, `useStillAllowed`), also in the dialog of a rule's
      name, which sends nothing more once its page closed it; a request already on its way cannot be recalled, and the
      hub refuses what the reader may no longer do.
  17. **No focus falls to the body** (06-web.md §12.1g "Focus and announcements"): the notice of a new rule takes the
      focus where "New rule" went with it, as the archive's does; a control that goes while it has the focus - "New
      rule", the rule's actions, the choice of the workgroup - hands it on to the page's heading (`useHandOnFocus`).
- *The switch* (invariants 10 and 11).
  Off, and on a hub from before it, the entry and the view are not offered, every address is the not-found page and
  nothing is read; a reader without the organization's scope is told that the configuration is open to members only and
  reads nothing (invariant 16).
  It reuses WM-19a's parts (the notice line, the hold until the re-read) and changes one of them on purpose:
  `useConfigPage` no longer gives the answer of a read while the reader's verified log denies the organization's scope,
  so a scope lost after the read leaves no row on any page that uses it - the issue types, the resolutions and the
  topic's settings as well, all behind the switch, so nothing changes with it off.
  The other shared component that changes is the action group, by an opt-in of its own (`flipStart`: the menu opens
  from the group's start where from its end it would leave the viewport, as the rule's head on a phone), which no other
  page takes.
- *Calm pages* (invariant 13).
  No entry of the calm guard's allow-list; the three full lists use the sub-page shell, are entered into the one-place
  check and measured by the volume gate (`e2e/volume/automation.spec.ts`; the volume data hold 2,000 rules, 200 of them
  not archived, and 500 runs of one rule).
- *ADR-1191.*
  The routes it calls were measured through the served hub at 5,000 and 100,000 tasks (hub-call inventory `M-PR2241`).
- *Design acceptance.* [design-acceptance/WM-15a](../design-acceptance/WM-15a/README.md).
- *Reused and added:* section 13, "Reused and added by WM-15a".
- *Exceptions to the invariants:* none.

**Built by WM-15b: the rules on the task page** (pull request #2577; the specification is 06-web.md §12.1i).

- *What it is.*
  The second part of WM-15 (section 8): the section "Automation" of the task page's detail column with the newest offer of a rule to start an agent, "Start an agent" and "Dismiss", and the newest five runs of the rules on the task; the full list of a task's runs `/o/:org/t/:task/rule-runs`, a route of the feature; and the rule named in the tab "History" as the one who made a change.
  The parts are `web/src/ui/screens/task/work/AutomationField.tsx`, `RuleRunsScreen.tsx` and `web/src/core/work/task-automation.ts`.
  No hub route, table, migration, event kind, command or statement is added or changed here; the browser newly calls the routes of WM-14 `GET /v1/tasks/{task}/rule-runs`, `GET /v1/tasks/{task}/offers` and `POST /v1/tasks/{task}/offers/{offer}/answer` (agent-parity.md, row `automation-task`).
  The agent tool keeps the list of a task's earlier, answered offers (`task offers`): the page shows the newest offer alone (point 1).
- *Settled here because the design left it open.*
  1. **The newest offer alone.**
     An open offer is always the newest (a rule makes an offer only while none is open on the task), so the section reads one offer (`limit=1`) and shows an answered or lapsed one as one line; the earlier offers stay the agent tool's.
  2. **"Taken" only after an agent was started** (the coordinator's decision 3 above).
     "Start an agent" opens the start form of the task page's "Start agent" (`startPrompt`, `startAgent`), starts the agent, and answers `taken` only after that; a start the hub refused leaves the offer open, and a failed answer after the start offers "Answer as taken again", never a second start.
     The offer and the task are read again when the start is chosen and once more after the device step, right before the prompt goes (`onPosting` of `startAgent`; follow-up #2628 of the reviews of #2577).
     An offer no longer open or no longer the reader's, or a task on which the hub no longer offers `start_agent`, sends nothing and closes the form, which also closes once a read of the section says so.
     The hub offers `start_agent` only while the task has no main session (`agent_hub.sessions.rows.task_actions`), so an agent started before that last read gets no prompt from the form; `startAgent` is `POST /v1/tasks/{task}/prompts`, a follow-up prompt once a main session exists.
     A window of that one read remains between the last read and the request: the prompts route has no condition that refuses a first prompt once a main session exists (its `running_only` is the reverse), and this package adds no hub change, so a start inside it reaches the new agent as a follow-up prompt.
     A start whose answer was lost (`answerInDoubt` of `web/src/core/tasks/send.ts`, as the capture form judges a lost `POST /v1/tasks`) is never said as failed and never sent again from the form: the section says that the agent may have been started and reads the task and itself again.
     Where the task's main session was created after the offer (`main_session_id` and that session's `created_at`, as the hub names them), "Answer as taken" is offered, also after a reload that lost the page's own memory of the start.
     Where the hub does not offer `start_agent` otherwise (an agent works on the task, or none can be started there now), only "Dismiss" is offered, with a sentence that no agent can be started on the task now; the page does not guess which of the hub's reasons holds.
  3. **"Dismiss" asks nothing first.**
     It changes nothing on the task, only the state of the offer, so it is no destructive action of C13 and gets no confirmation.
  4. **The person the offer was made to answers it**: an offer made to nobody is answered by whoever may write the task, and every other reader reads it; the hub judges each answer again and a refusal is said in words with a read of the section.
     An answer refused because the offer was answered or lapsed meanwhile reads the offer again first and says what it now shows (follow-up #2628).
  5. **No number on the way to all runs** (invariant 7).
     The hub names no total of a task's runs, so "Show all runs on this task" carries none and is offered when the hub names a further page.
  6. **The rule of a change in the history.**
     A rule's change is the hub's own audit row with the rule and its run in its detail (WM-14); while the switch is on, the history names that rule by its sealed name, "A rule" where it cannot be read, and "The platform" as before while it is off.
  7. **The names of the rules are read to the start** once a rule is shown (`readRuleNames`), as the rule pages of WM-15a read them, only by a member of the organization (invariant 16); a failed read is said once and the rules read "Rule without a name".
  8. **The version follow-up of #2277 is not part of this package.**
     The open to-do of #2277 names the writes of a topic's list of types (`web/src/core/work/topic-settings.ts`), which are WM-19b's page, and the whole writes of a rule, which the switch and the editor of WM-15c take up (the coordinator's decision 1 above); this package writes no rule, no topic setting and no versioned object, only the answer of an offer, which the hub takes once.
  9. **The section stays as the hub holds it** (follow-up #2628).
     An offer or a run changes no field of the task's row (the hub only announces them, `agent_hub.automation.engine`), and a rule acts after the change that triggered it, so the row's live frame alone does not bring them.
     The section reads again on every notification of the reader about the task's automation (`task.agent_offer`, `automation.notice`, a live `notification` frame), after every reconnect or resync of the live channel, when the page is visible again and every minute while it is visible; no hub route is added.
     It uses the glance's hook and interval (`useFreshReload`, `GLANCE_REFRESH_MS`) with `focus`, which the glance does not pass, so it also reads when the window gets the focus again while the page is visible.
     The person an offer or a notice is made to sees it at once (while that person keeps the preference on), every other reader within a minute or on coming back; at most one read runs per task, and what changes meanwhile asks for one more, as the tab "History" reads.
- *The switch* (invariants 10 and 11).
  Off, and on a hub from before it, the section is not shown, the full list's address is the not-found page, nothing is read and the history reads as before; only the people of the task's workgroup read the section (invariant 16).
  No shared component changes: `parsePage` of `web/src/core/work/automation.ts` is exported for the task's pages, unchanged.
- *Calm pages* (invariant 13).
  No entry of the calm guard's allow-list; the section shows five runs at most and the full list uses the sub-page shell, is entered into the one-place check and measured by the volume gate (`e2e/volume/automation.spec.ts`; the volume data put 250 of the rule's 500 runs and an open offer on the big task).
- *ADR-1191.*
  The three routes it calls hold under the measurement of WM-14 (hub-call inventory `M-PR1837`: the runs of a task, the offers and the answer at 500,000 runs and 20,000 offers, at the default page), and the names read to the start under `M-PR2241`.
  The pages of 5 and 1 the section asks for and the pages of 200 of the full list were not measured themselves in this package: not measured.
  The page `index.html` of the new route is `partly measured` (`P-PR2817`) like the other routes of the web client after the snapshot (hub-call inventory C4).
  The check before a start (follow-up #2628) also calls `GET /v1/tasks/{task}` and the newest offer, twice per start (when it is chosen and right before the prompt goes).
  `GET /v1/tasks/{task}` is the open violation [V60](../hub-call-inventory/V60.md) (repaired by #1851, a violation until a run of CI measures it within the bound), which the task page already calls when it opens and `startAgent` after every start; it is no new route and no raised limit, and V60 stays open.
  The reads of the section every minute while the page is visible, after every reconnect or resync of the live channel and when the window gets the focus again add the two calls above per open task page and occasion, one read at a time.
- *Design acceptance.* [design-acceptance/WM-15b](../design-acceptance/WM-15b/README.md).
- *Reused and added:* section 13, "Reused and added by WM-15b".
- *Exceptions to the invariants:* none.

### 11. The feature switch per environment

**Decision.**
Work management ships behind one feature switch, `work_management`, as package WM-01 builds it in
pull request #914.
The names below are that pull request's; they are on `develop` once it is merged.

- **One versioned file.**
  `src/agent_hub/features.json` names per feature one switch per environment: `dev`, `stg`
  and `prd` of ADR-758, and `local` for a hub outside the three (development and the test suites).
  The line of `work_management` there is its switch in each environment; no document states its position.
  Switching it on in an environment is a
  one-line change of that file in a pull request; the release pull requests carry it along the branches.
- **The hub is the switch, and nothing else is.**
  The hub reads the file at its start (`agent_hub.features`); a file
  out of form stops the start.
  Its environment follows from the host of its public URL by the rule of ADR-758 §1
  (`environment_of`, the twin of the runner's function of the same name, both tested against one vector list).
  No
  environment variable, no setting of a device and no client switches a feature (E-50, E-76).
  Because `local` is
  on, production is off through its DNS host alone: a host that is no DNS name with a zone is the one kind that
  reads as `local`, and a production hub is never given one.
- **A route** declares its feature; while the feature is off the hub's app is built without the route
  (`served_routes` of `agent_hub.http.routing`), so its path is answered like any unknown path.
- **A task field** is an entry of a registry (`TaskField` of `agent_hub.tasks.fields`, one file per area) that
  names its feature; while the feature is off the hub refuses the field in a request and tells it apart from an
  unknown name.
- **What an answer computes for the caller at read time** (section 13 says what that is) stands in a per-reader
  object beside the task row
  (`agent_hub.tasks.reader`, one file per area), never in the row, because the row is sent as one frame to every
  reader.
  It is answered only while the feature is on.
- **The clients read the switch from the hub's public configuration** and hold none of their own.
  The web client
  leaves the routes of a switched-off feature out of its router and hides their navigation entries
  (`web/src/core/work/features.ts`).
  A command of the agent tool asks the hub before its first request to the
  feature and ends with one refusal, saying that work management is switched off on this hub (`agent_platform.work`).
  A hub from before the switch counts as off for both.
- **A sealed event kind** is listed with its feature (`KIND_FEATURES` of `agent_hub.features`; added by the package
  WM-10 with the first such kind).
  While the feature is off the hub takes no new event of the kind - it is refused
  like a kind the hub does not have, on every way into the event store - and no read can name the kind; events of the
  kind that were stored while the feature was on stay stored and valid (invariant 10).
  A read that names the kind in
  `kinds` is answered byte for byte like a read that names a kind the hub never had, and that is a refusal: the hub
  refuses an unknown kind in `kinds` with `400 request_invalid` on the base (`parse_kinds` of
  `agent_hub.events.routes`), it does not ignore it.
  So a client must not name such a kind to a hub that has the
  feature off, or the whole read fails:
  - The web client gives a kind its feature in one table (`KIND_FEATURES` of `web/src/core/work/kinds.ts`).
    It and
    the hub's table are tested against `contracts/vectors/features/kinds.json`; the package that adds a sealed kind
    of a feature adds its row in both and in the vectors.
    The list of kinds of a read that can hold such a kind is
    built from the features the hub publishes (`servedKinds`): a kind of a feature that is off, of a hub that
    publishes no features, or before the configuration is read, is left out.
    Today that is the pull after a
    `resync` frame, which names every kind that does not arrive in masses; every other read of the web client names
    fixed kinds, none of a feature, and a test keeps every other module from naming one.
  - The agent tool names a kind of a feature only in a command of that feature, which asks the switch first
    (`agent_platform.work`); the runner names only the kinds of its own consumers, none of a feature.
  - Every place of the hub that takes the name of an event kind from a request asks one function, `served` of
    `agent_hub.events.store`: the read of a scope's events (`kinds` of `GET /v1/scopes/{scope}/events`, also for
    a support person and an agent) and the device pull (`kinds` of `GET /v1/device/pull`).
    An event that is
    written names its kind in its header and is refused by rule E3 of the kind matrix, to which the event
    store names the switched-off kinds (`switched_off`), whichever route carries it.
    The hub has no other such place: the live stream takes no kind (it carries the events that are stored,
    and none of a switched-off kind is stored anew), the audit routes filter by action, the backup takes whole
    tables, and no route of subscriptions, exports or administration takes the name of an event kind.
  - The gate is one per hub process (`configure` of `agent_hub.events.store`), set when the app is built, like the
    registry of the task fields (`agent_hub.tasks.fields`): a second app built in the same process replaces it.
    A
    hub process runs one app; the tests set the gate per test.
- **A query parameter of an existing route** that belongs to a feature is declared with the route
  (`query_features` of `HubRouter`, parameter name -> feature; added by the package WM-10).
  While the feature is off
  the parameter is none of the route's (`off_parameters` of `agent_hub.http.routing`): the request pipeline, which
  refuses every name a route does not have (`check_query` of `agent_hub.http.pipeline`), refuses it before the
  route runs, so the request is answered exactly like one with any unknown parameter.
  A declaration that names no
  parameter of its route, or no known feature, stops the start.
- **Every later package** declares its routes, fields, query parameters, sealed kinds, per-reader parts, web routes
  and navigation entries through these extension points and adds no second switch.
  What the switch never switches off is in section 12.

**Where each datum lives.**
The switch is a file of the repository; the hub publishes its own state.
No data of
people is involved.

**Compatible.**
While the switch is off, the hub, both clients and every existing page and command behave as before
this design (section 12).

**Rejected.**
*An environment variable per host:* not versioned, set by hand and invisible in review.
*A switch per
organization:* a second way a feature goes live, beside the branches of ADR-758.
*A switch in the clients:* a client
would decide what the hub serves.
*A refusal code of its own for a switched-off route:* it would tell a caller that
a route exists.

Settled by the package WM-01 in its own pull request: routes and their fields, rights per route, audit and read
actions, contracts, database tables and indexes, bounds, pages and their routes, commands and options, tests.

## 12. Invariants every package keeps

These were decided once, across the sections, and are not decided again per package.
A package that cannot keep
one records the exception and its reason in its amendment of this ADR.

1. **A task is changed only with `task:write` on it, except by the container rule.**
   An act over several tasks –
   planning into a sprint, ranking, a bulk edit, a rule's action – changes the tasks the acting person may write and
   leaves the others as they are.
   *Why:* the right is `wg:write` on the task's workgroup (03-api.md §3), and neither
   planning nor a rule may widen it.
   **The container rule:** an act on a container – a status archived, a topic given
   another workflow, a sprint completed or archived, a board archived or changed to Kanban – that would leave tasks in
   a place that no longer takes them moves all those tasks, as an integrity change of the hub: also the tasks the
   acting person may not write or cannot read.
   Where the tasks go is decided by the kind of container.
   For a status
   that goes, the target is part of the workflow's configuration (section 1): the status that takes over, named by
   whoever may configure the workflow, else the default status of the same category; that is configuration of the
   container, not planning of tasks.
   For a sprint or a board, no person places tasks they may not write into a sprint
   or other planning container of their choice: on completing or archiving a sprint and on archiving a board or
   changing it to Kanban such tasks go to the backlog.
   Each move is kept and audited on its task, with the act's actor
   and marked as the hub's consequence of that act.
   *Why:* whoever acts on a container need not write every workgroup
   it spans – on the base even an admin of the organization without explicit access only reads a workgroup
   (`wg_access` of `src/agent_hub/log/state.py:222`, [ADR-058](058-admins-read-every-workgroup.md)) –, and a task left
   in an archived status or in a sprint that is closed would stand in no workflow and appear in no backlog.
2. **Nothing reveals a task to a person who cannot read it.**
   No list, count, figure, refusal or notification tells of
   such a task, and a request that names one is answered like one that names none; the answer and the pages of an act
   under the container rule show the acting person no count and no ID of such tasks.
   *Why:* reading is a right on the
   workgroup; a board, a sprint and a rule span workgroups.
   Two exceptions are decided here; each reveals a number and
   no ID and no content of such a task.
   A key tells how far the numbering of its topic has run, as
   `#<number>` does for the organization today (the trigger `task_number` counts on the organization's row of
   `task_counter`).
   And a refusal at a container's bound – the capacity of a sprint (section 4) – tells that the
   container is full, from which a reader can tell how many of its tasks they do not see; a bound per reader would be
   no bound.
   The count of a column against its WIP limit (section 3) falls under the same exception.
3. **A tree lives in one workgroup, and a task's workgroup never changes.**
   A parent, its children and their epic
   are tasks of one workgroup.
   *Why:* whoever reads or writes a task then reads or writes its whole tree, so
   invariants 1 and 2 hold for every figure and act of a hierarchy without an exception.
   On the base the workgroup
   of a task is written when the task is inserted (`create_task` of `src/agent_hub/tasks/service.py`, `create` of
   `src/agent_hub/tasks/requests.py`) and by no later statement of `src/agent_hub`; no route moves a task (D-906-8).
4. **A rule names no task.**
   Its conditions, its actions and the record of its runs hold no ID of a task but the
   task of the run.
   *Why:* every member reads the rules (invariant 2; D-906-9).
5. **Every change of a stored value is kept and audited.**
   An overwritten value stays readable in the history, the
   change is an audit row of the task or object it changes, and whatever people can remove is archived, ended or
   voided (a choice of this design, not a demand of [E-66](../KONZEPT.md#e-66)).
6. **A previous release's writes stay valid.**
   During a rollout and after a rollback the code of the previous hub
   release writes into the new schema.
   The hub repairs what such a write leaves invalid and never refuses what it
   wrote itself.
   *Why:* a release must not need its predecessor stopped (ADR-758).
   *Exception:* the four tables of a topic's configuration during the one transition of migration `20261223193552_topic_per_org` to the keys by organization and topic (section 1, "The exception to invariant 6 for this cut").
7. **Every figure, total, count and state a page shows comes from one hub answer** (`CONTRIBUTING.md`, "The
   frontend shows what the database holds"; E-58).
   The only cases a client forms itself are those that only
   plaintext at the hub could change; they are listed in D-906-11.
8. **No endpoint answers without a bound, and every list has a stated order** (03-api.md §1,
   [ADR-086](086-volume-resilience.md)); every configuration object has a maximum, also for what is archived.
9. **Every sealed body fits the event size limit** of the hub (03-api.md §12).
   A package that seals a list bounds
   the list so that its largest form fits.
10. **The switch gates what people and agents can reach – routes, fields, event kinds, jobs and the user interface –
    while the integrity that keeps stored data valid stays on** in every environment.
    *Why:* data written while the
    switch was on, or by another environment's release, must stay valid when it is off.
11. **A package that changes how an existing page, route or command behaves keeps the existing behaviour while the
    switch is off.**
    *Why:* "off in staging and production" means that those environments are unchanged.
12. **Nothing parses or decides on a device** ([E-76](../KONZEPT.md#e-76)): no query, no rule, no transition check
    and no figure is computed by the device's own code, the runner and the guest agent.
    The agent tool is a client
    and no part of it, also where its copy runs in a guest (section 6).
13. **Every new page is a calm page from the building blocks, with its one place**
    ([E-70](../KONZEPT.md#e-70), [E-61](../KONZEPT.md#e-61)); no entry is added to the allow-list of the calm guard.
14. **A package changes only the specification text of what it builds.**
    It writes the sections of its own
    function, and a statement of an existing ADR or specification that its function changes is changed by that
    package, in the same pull request (`REVIEW.md`, "A changed rule, an old text").
15. **One rule for days.**
    A figure or state shown to a reader that depends on a day – overdue, the day buckets of a
    report – is computed by the hub for the time zone the reader's request names - `UTC` or a region's zone of the IANA zone database (section 6) -, and for UTC when
    the request names none.
    Everything the hub does without a reader – the trigger and the notification of a due
    day, the day bounds of a sprint in stored data – uses the UTC day.
    No client computes a day-dependent state, with
    one exception: inside the part of a query the client evaluates, the client makes every day-dependent comparison,
    a function of the reader's day and a time value compared with a day alike, for the same time zone it sends to the
    hub (section 6; D-906-11, case 1).
    *Why:* a day is a figure like any other (invariant 7), and a job has no reader whose day it could take.
16. **A reader who cannot open the organization's sealed events sees no name sealed for the organization.**
    Today that
    is a support person, who reads the workgroup scope only and never holds the organization key
    ([ADR-096](096-support-release.md) §2, ADR-636 point 3).
    Nothing is released to such a reader for work management:
    what a support release gives is not extended, and no prefix or name is copied into an event sealed for the
    workgroup or into a hub column.
    What such a reader sees instead is the same in every client and package: a task is
    named by its handle `#<number>`, exactly as in a topic without keys, and a key written in a text stays plain text;
    a status is shown by its category; a built-in type by its built-in name and an own type by the built-in label of
    its level, each with its own icon, whose code is a hub code and not sealed; every other name sealed for the
    organization – of a workflow, a transition, a resolution, a board and its columns, a sprint, a saved filter, a
    dashboard, a rule – by a neutral built-in label.
    Names sealed for the workgroup stay readable as today.
    Such a
    reader configures nothing, and the support pages get no page of work management: this covers only where an
    existing support page names a task or shows its fields.
    *Why:* the organization key carries every name of the
    organization (ADR-096 §2), and a hub that held a name in clear would break zero knowledge.

## 13. Reused and added

**Reused.**
Every place is that of `develop` at `0f1b51e5` (2026-12-11), named with its function, which is what a
later reader looks for when lines have moved.

- Existing element: the one write of a task's ticket fields, with the close on `completed`
  - Place: `src/agent_hub/tasks/routes.py:243` (`put_fields`), `src/agent_hub/tasks/fields.py:101` (`update`, which calls `close_task` and `stop_sessions`, lines 126–129)
  - Built on by: every write of a new hub field of a task, a status change with its checks included (§1–§5, §9); a rule's action (§8); a bulk edit, which sends it once per task and adds no route (§10)
- Existing element: the three status codes and the urgencies
  - Place: `src/agent_hub/tasks/fields.py:40` (`STATUSES`), `:41` (`URGENCIES`); the trigger `task_status` of `src/agent_hub/db/migrations/0044_captured_tasks.sql:30`
  - Built on by: the categories (§1); the priority of a card
- Existing element: the hub's own move to `inProgress` on the first prompt
  - Place: `src/agent_hub/tasks/fields.py:162` (`start_progress`)
  - Built on by: the hub's own status changes (§1)
- Existing element: the topic check
  - Place: `src/agent_hub/tasks/fields.py:65` (`topic_known`)
  - Built on by: everything that belongs to a topic (§1–§5)
- Existing element: the task list of a workgroup and its orders
  - Place: `src/agent_hub/tasks/routes.py:295` (`list_tasks`), `src/agent_hub/tasks/read.py:73` (`ORDERS`)
  - Built on by: the hub part of a query, the order by a hub field, the children of a task (§2, §6)
- Existing element: the task counters
  - Place: `src/agent_hub/tasks/routes.py:369` (`task_counts`), `:444` (`task_counts_across`)
  - Built on by: the count of a query and of its groups (§6, §7)
- Existing element: task links and their kinds
  - Place: `src/agent_hub/tasks/links.py:45` (`KINDS`), `:104` (`create`)
  - Built on by: the dependencies of the timeline (§5)
- Existing element: the number of a task
  - Place: `src/agent_hub/db/migrations/0037_main_agents.sql:51` (the trigger `task_number`)
  - Built on by: the handle beside the key (§2; invariant 2)
- Existing element: the settings of a person
  - Place: `src/agent_hub/me/routes.py:370` (`put_user_settings`)
  - Built on by: theme, shortcut switch, notification preferences (§9, §10)
- Existing element: the public configuration
  - Place: `src/agent_hub/config_api/routes.py:34` (`get_config`)
  - Built on by: the switch (§11)
- Existing element: the environment rule
  - Place: `src/agent_runner/github/approval_policy.py:285` (`environment_of`)
  - Built on by: its twin in the hub (§11)
- Existing element: the route declaration with its read log
  - Place: `src/agent_hub/http/routing.py:95` (`make_spec`), `:134` (`HubRouter`)
  - Built on by: every new route; its feature (§11)
- Existing element: the audit chain and its actor kinds
  - Place: `src/agent_hub/audit/chain.py:54` (`ACTOR_KINDS`), `:56` (`AGENT_ACTORS`)
  - Built on by: every change; a rule as an actor (§8); the report projections (§7)
- Existing element: the storage classes of the deletion ban
  - Place: `src/agent_hub/storage/history.py:194` (`HISTORY`), `:521` (`CLASSES`)
  - Built on by: every new table (§12, invariant 5)
- Existing element: hub jobs
  - Place: `src/agent_hub/jobs/runner.py:75` (`Job`)
  - Built on by: the job that runs rules (WM-14, §8) and the one job that finds due days (WM-09, §9)
- Existing element: content-free notifications
  - Place: `src/agent_hub/notifications/rules.py` (`TASK_REPLY`, line 458, and the kinds beside it)
  - Built on by: the new kinds (§9)
- Existing element: the event size limit
  - Place: `src/agent_hub/config.py:170` (`event_ct_bytes` of `LIMITS`)
  - Built on by: invariant 9
- Existing element: the saved view
  - Place: `web/src/core/tasks/views.ts:285` (`parseView`), `:39` (`VIEW_MODES`)
  - Built on by: the situation board stays a mode (§3); saved filters stand beside it (§6)
- Existing element: the row and the card of a task
  - Place: `web/src/ui/screens/tasks/TaskItem.tsx:301` (`TaskItem`), `:355` (`TaskBoardCard`)
  - Built on by: the rows of backlog and timeline, the card of the status board (§3–§5)
- Existing element: the situation board
  - Place: `web/src/ui/screens/tasks/TaskTable.tsx:372` (`TaskBoard`)
  - Built on by: stays its own view (§3)
- Existing element: the table, the filters, the views bar, the status mark
  - Place: `web/src/ui/screens/tasks/TableView.tsx:968`, `TicketFilters.tsx:64`, `ViewsBar.tsx:66`, `StatusMark.tsx:74`
  - Built on by: bulk edit, the query beside the filters, saved filters, the agent's state beside the lozenge (§6, §10)
- Existing element: the capture form
  - Place: `web/src/ui/screens/tasks/CaptureForm.tsx:38` (`CaptureForm`)
  - Built on by: "Create" from everywhere (§10)
- Existing element: the parts of the task page
  - Place: `web/src/ui/screens/task/TaskFields.tsx:85`, `TaskCustomFields.tsx:282`, `TaskLinks.tsx:341`
  - Built on by: the two columns (§10); the link form accepts a key (§2)
- Existing element: how a task is named
  - Place: `web/src/core/tasks/directory.ts:255` (`selectTitle`, read wherever the web client shows a task's title), `src/agent_platform/agentnames.py:138` (`handle`, the `#<number>` of the agent tool's task objects)
  - Built on by: the shared part that names a task; the key beside the handle (§2)
- Existing element: the table's range filters
  - Place: `web/src/core/tasks/views.ts:138` (`RANGE_COLUMNS`), `web/src/core/tasks/table.ts:129` (`localDay`)
  - Built on by: become the hub's (Context; §6)
- Existing element: the renderers of sealed text
  - Place: `web/src/ui/task-tabs/chat/LinkedText.tsx:11` (`LinkedText`: prompts), `web/src/ui/task-tabs/chat/Markdown.tsx:56` (`Markdown`: an agent's output, whiteboard entries)
  - Built on by: a key in such a text becomes a link (§2)
- Existing element: the calm building blocks
  - Place: `web/src/ui/calm/Overview.tsx:52`, `FullListPage.tsx:109`, `FilterBar.tsx:80`, `Disclosure.tsx:94`, `StateLabel.tsx:15`, `TimeLabel.tsx:37`, `NameWithId.tsx:26`, `ResponsiveTable.tsx:66`, `ActionGroup.tsx:47`
  - Built on by: every new page; the lozenge extends `StateLabel` (§10)
- Existing element: the windowed list, the picker, the sheet
  - Place: `web/src/ui/lists/WindowedList.tsx:169`, `web/src/ui/lists/Picker.tsx:29`, `web/src/ui/responsive/Sheet.tsx:16`
  - Built on by: full lists, pickers and the palette, dialogs on a phone (§10)
- Existing element: the shell
  - Place: `web/src/ui/shell/Nav.tsx:72` (`Nav`), `CategoryNav.tsx:13`, `Header.tsx:41`, `icons.tsx:37` (`ShellIcon`)
  - Built on by: the tree, the page bar, the header actions, the icon pattern (§10)
- Existing element: the charts
  - Place: `web/src/ui/charts/RangeSwitch.tsx:8` and the chart wrapper beside it
  - Built on by: the reports (§7)
- Existing element: the reload on a round of the live channel
  - Place: `web/src/ui/hooks/useLiveReload.ts:9` (`useLiveReload`)
  - Built on by: every new page that shows live data
- Existing element: the agent tool's ticket commands
  - Place: `register` of `src/agent_platform/taskviews.py:939`, `tasklinks.py:164`, `taskimport.py:798`, `taskhistory.py:343`, `customfields.py:1027`
  - Built on by: the pattern of the new commands; import and history gain the new fields

**Added,** by kind (the names are the packages'):

- hub tables for workflows, resolutions, own types, keys, boards, sprints, rules with their runs and offers,
  watchers, mentions and work logs; columns of the task for status, resolution, type, parent, colour, rank, sprint,
  points, dates and estimates; projections of the audit rows; jobs for rules and due days;
- sealed event kinds for the names and texts of those objects, for saved filters and for dashboards; where a new
  kind is entered, and by whom, is the rule of section 2 of the package list;
- routes where the hub must compute what no existing route gives – the transitions a task may take, the board, the
  backlog, the timeline, the reports – and fields, filters, groups and orders of the existing routes for everything
  else;
- the query grammar with its field lists and vectors, and one parser each in the web client and the agent tool;
- the pages of section 10 with the shared parts they are built from (lozenge, icons, avatar, key link, progress,
  drag and drop), the theme tokens, the shortcut registry;
- one command group of the agent tool per new kind of object, and new options of the existing task commands;
- the feature switch and its extension points (section 11).

**New beside an existing element** (`REVIEW.md`, "Deviation": the element and its different job).
The design decides
three; a package that adds another names it in its pull request.

- New: the per-reader object
  - Existing element: the task row
  - Its different job: the row is one object for every reader and is sent as a frame; the per-reader object holds what an answer computes for the caller at read time – what differs per caller (the caller's own watching, the overdue state for the caller's day) and figures counted over what the caller reads (a parent's progress, its point and time sums) – and is never sent as a frame
- New: a watcher
  - Existing element: the pin of a task ([ADR-715](715-who-started-whom.md))
  - Its different job: a pin orders the start tree for one person; a watcher is notified of changes
- New: the saved filter
  - Existing element: the saved view (ADR-455 §6)
  - Its different job: a view holds the simple filters, columns and mode in a closed form that older clients apply; a filter holds a query text, which a view must not

**WM-17** (the web side of section 9; places of the branch `feature/wm-17-watchers-time`, named with their function).

Every entry below is checked against the branch by a script: the file exists, the line declares the name, and for a
reused element of the web client a file of the package imports it and uses it beyond the import.

- Reused (as they are):
  - the hub routes of WM-16a and WM-16b, called over HTTP: `src/agent_hub/watchers/routes.py:104` (`put_watch`), `:139` (`post_mentions`), `src/agent_hub/worklogs/routes.py:128` (`post_worklog`), `src/agent_hub/me/routes.py:499` (`put_user_settings`, which takes `work_notifications`);
  - the reads and writes of the task client: `web/src/core/tasks/tickets.ts:276` (`putFields`), `web/src/core/tasks/send.ts:571` (`loadTask`), `web/src/core/tasks/org-events.ts:58` (`readEvents`), `:76` (`postEvent`);
  - the store: `web/src/core/store/slices/me.ts:38` (`setProfile`), `web/src/core/store/slices/readers.ts:119` (`staleReaders`), `web/src/core/store/slices/notifications.ts:187` (`detailText`), `web/src/core/store/slices/pulls.ts:122` (`AUTO_FIX_REASONS`);
  - work management: `web/src/core/work/transitions.ts:169` (`pageRefusal`), `web/src/core/work/features.ts:19` (`featureOn`), `:33` (`workManagementOn`);
  - the per-reader object and its read: `web/src/ui/work/hooks.ts:127` (`useReader`);
  - the calm building blocks: `web/src/ui/calm/FullListPage.tsx:184` (`FullListPage`), `StateLabel.tsx:42` (`StateLabel`), `TimeLabel.tsx:43` (`TimeLabel`), `RowMenu.tsx:23` (`RowMenu`), `web/src/core/calm/time.ts:115` (`exactTime`);
  - the confirmation of a destructive change: `web/src/ui/screens/members/ActionDialog.tsx:89` (`ActionDialog`);
  - the searchable picker of a person, on `lists/Picker.tsx`: `web/src/ui/merges/parts.tsx:69` (`PersonPicker`);
  - the shared parts of the task page: `web/src/ui/screens/task/work/parts.tsx:39` (`refusedText`), `:26` (`useSaid`), `:17` (`useTaskWords`), `:90` (`focusBack`);
  - the shared parts of work management: `web/src/ui/work/DragDrop.tsx:742` (`PendingMark`), `:827` (`RefusalBox`), `web/src/ui/work/Avatar.tsx:40` (`Avatar`);
  - the announcements and the failed read: `web/src/ui/a11y/LiveRegion.tsx:14` (`LiveRegion`), `web/src/ui/screens/errors/pages.tsx:61` (`LoadError`);
  - names: `web/src/ui/names/names.tsx:16` (`personName`), `web/src/ui/screens/tasks/hooks.ts:36` (`useDirectory`), `:28` (`useOrgView`);
  - the renderer of a prompt's text: `web/src/ui/task-tabs/chat/LinkedText.tsx:14` (`LinkedText`, inside `MentionText`).
- Changed (existing elements this package extends):
  - `web/src/core/tasks/tickets.ts:170` (`WorkFields`: `estimate_seconds`, `remaining_seconds`), `web/src/core/tasks/send.ts:181` (`sealWg`: the kind `task.worklog` and a `ref`);
  - `web/src/core/chat/actions.ts:119` (`sendPromptEvent`: the stored event's ID for the mention), `web/src/core/notifications/text.ts:405` (`notificationNames`: the acting person and the sprint, and whether the switch is off), `:212` (`notificationMessage`: the kinds of the registry, a kind new with work management only while the switch is on);
  - `web/src/ui/task-tabs/chat/ChatComposer.tsx:76` (`useComposer`: the mentions of a sent prompt, the failures of earlier prompts, the fold's "Try again" and the bound of 20 people), `:181` (`ChatComposer`: the picker and the notice), `web/src/ui/task-tabs/terminal/TerminalTab.tsx:145` (`ClaudeCodeView`: the notice of the mentions below the terminal's prompt);
  - `web/src/ui/chat-items/prompt.tsx:55` (`Prompt`: a mention as `@<name>`, never cut by the clip, while the switch is on), `web/src/ui/screens/notifications/text.tsx:51` (`NotificationMessage`: the changed fields in words);
  - every other place of a prompt's text reads a mention as `@<name>` while the switch is on, and renders as before while it is off: `web/src/ui/claude-items/prompt.tsx:26` (`ClaudePrompt`), `web/src/ui/task-tabs/chat/PromptQueue.tsx:115` (`ClaudeQueueRow`); `web/src/ui/lists/Clipped.tsx:41` (`useClipped`: an optional `boundary`, so a clip cuts no mention in half);
  - the sub-page of the children (WM-08) uses the shared parts of the sub-pages below instead of its own copies: `web/src/ui/screens/task/work/ChildrenScreen.tsx:190` (`ChildrenScreen`: `TaskOfPage`; its first failed read `FailedRead`, with its own words and test IDs, its markup byte-identical to WM-08's);
  - the end-to-end helper `web/e2e/helpers/whiteboard.ts:80` (`team`: Bob joins through `addReader`);
  - `web/src/core/store/slices/notifications.ts:15` (`NOTIFICATION_KINDS`: the kinds of work management and `prompt.waiting_for_device`, a gap of develop), `web/src/core/store/slices/readers.ts:81` (`isTimeSums`);
  - `web/src/ui/screens/task/work/DetailColumn.tsx:124` (`DETAIL_SECTIONS`), `web/src/ui/screens/task/work/parts.tsx:60` (`DetailItem`: `focusRef`, and `wide` for a section across the whole column), `web/src/ui/task-tabs/chat/Markdown.tsx:101` (`Markdown`: a mention as the marked name);
  - the registries: `web/src/core/work/kinds.ts:31` (`KIND_FEATURES`: its two kinds by the constants below), `web/src/core/lists/ids.ts:3` (`LIST_IDS`: `task.watchers`, `task.worklogs`), `web/src/core/monitoring/views.ts:8` (`VIEW_PATTERNS`: the two routes), `web/src/ui/screens/task/routes.tsx:15` (`routes`: the two pages).
- Added:
  - the event kinds: `web/src/core/work/kinds.ts:26` (`SPRINT_PROFILE`), `:28` (`TASK_WORKLOG`);
  - the registry of the notification kinds: `web/src/core/notifications/work-kinds.ts:68` (`fieldsOf`: the changed fields of a notification), `:91` (`WORK_KINDS`), `:180` (`preferencesOf`), `:189` (`PREFERENCES`), `:192` (`isWorkKind`);
  - watchers and mentions: `web/src/core/work/watchers.ts:59` (`parseWatcherPage`), `:68` (`loadWatchers`), `:82` (`setWatching`), `:91` (`addWatcher`), `:99` (`nameable`), `:109` (`byName`), `:124` (`mentionText`), `:135` (`mentionClip`), `:145` (`mentionedIn`: every person, never cut), `:157` (`mentionParts`), `:180` (`postMentions`);
  - time and the logs: `web/src/core/work/worklogs.ts:62` (`parseTaskTime`), `:80` (`rowTime`: the hub's time of a task row), `:119` (`loadWorkLogs`), `:153` (`logProblem`: what keeps a log from being sent), `:190` (`logWork`), `:215` (`writeNote`), `:230` (`voidWorkLog`);
  - the notes and the durations: `web/src/core/work/worklogs.ts:252` (`noteOf`), `:265` (`notesOf`: the sealed notes of a log and of a list), `:284` (`NotesKnown`), `:298` (`loadNotes`), `:341` (`applyLogChange`), `:356` (`logState`: live, voided or replaced), `:363` (`mayCorrect`), `:378` (`formatDuration`), `:393` (`parseDuration`);
  - the preferences: `web/src/core/work/preferences.ts:14` (`selectPreferences`), `:35` (`savePreference`), `web/src/ui/settings/sections/work-notifications/index.tsx:35` (`WorkNotificationsSection`: one change saved at a time, the others waiting in line);
  - the sections: `web/src/ui/screens/task/work/WatchersField.tsx:52` (`useWatcherList`: the hub's count and first watchers), `:73` (`WatchersSection`), `TimeField.tsx:95` (`useLogPages`: a log applied while a page is read stands once), `:149` (`useNotes`), `:197` (`TimeSection`), `:448` (`LogForm`), `:921` (`LogRow`);
  - the pages: `web/src/ui/screens/task/work/WatchersScreen.tsx:134` (`WatchersScreen`), `WorkLogsScreen.tsx:174` (`WorkLogsScreen`);
  - the shared parts of the sub-pages of the task page (also used by the children's sub-page of WM-08): `web/src/ui/screens/task/work/TaskOfPage.tsx:24` (`FailedRead`), `:66` (`TaskOfPage`: the retries and their focus belong to the task of the address);
  - the notices of the mentions of a prompt input: `web/src/ui/task-tabs/chat/Mentions.tsx:83` (`MentionNotices`: with the fold), `:92` (`NO_NOTICES`), `:95` (`EARLIER`: at most three earlier notices one by one), `:120` (`noticesBefore`), `:129` (`noticesAfter`: the rule of the earlier failures and the fold, section 10 item 10);
  - the notices kept for the task beyond a composer: `web/src/ui/task-tabs/chat/Mentions.tsx:150` (`HeldNotices`), `:161` (`heldNotices`: per task for the signed-in page load, afresh after a sign-out), `:181` (`useMentionNotices`), `:205` (`heldLatest`);
  - the mention in the prompt: `web/src/ui/task-tabs/chat/Mentions.tsx:213` (`MentionPicker`), `:403` (`MentionNotice`), `MentionText.tsx:11` (`MentionText`), `ChatComposer.tsx:292` (`ComposerMentions`: the notice of both prompt inputs and the folded line);
  - the end-to-end helper of a further reader: `web/e2e/helpers/whiteboard.ts:60` (`addReader`);
  - focus after a commit: `web/src/ui/a11y/focusAfter.ts:9` (`useFocusAfter`: the same function on every render, so a page drops a target it no longer wants).
- New beside an existing element (`REVIEW.md`, "Deviation"):
  - New: the mention picker of the prompt (`MentionPicker`)
  - Existing element: the searchable picker (`web/src/ui/lists/Picker.tsx`, `Picker`)
  - Its different job: `Picker` is a dialog's list of choices, its search shown only beyond its bound and every row a control of its own; the mention picker completes at the caret of the prompt - a combobox whose search field keeps the focus while the arrow keys move the active option and Enter inserts it; it is bounded the same way (eight people and the picker's note of how many match)

**Reused and added by WM-12** (amendment of this section; the reports of §7).

- Reused: the audit chain, its `seq` given under the audit lock to the commit (`src/agent_hub/audit/chain.py:50`, `AUDIT_LOCK`): the cursor of the job reads committed rows only
- Reused: the cursor job of the audit verification, its steps under a tried advisory lock and its passes with a pause (`src/agent_hub/audit/verification.py:244` `verify_step`, `:264` `verify_pass`): the shape of `step` and `project_pass` of `agent_hub.reports.projection`
- Reused: the commit without a wait for the disk's flush of the request nonce (`src/agent_hub/http/nonces.py:46` `INSERT`, `set_config('synchronous_commit', 'off', true)` in the same statement): the statement that tries the lock of a step of `agent_hub.reports.projection` (`_TRY_LOCK`)
- Reused: hub jobs and their discovery (`src/agent_hub/jobs/runner.py:75` `Job`, `src/agent_hub/registry.py:36` `JOBS`): the job `reports.project`
- Reused: the CLI extension point (`src/agent_hub/registry.py:37` `CLI`): `agent-hub reports-reset`
- Reused: the routes with their feature and read action (`src/agent_hub/http/routing.py:174` `HubRouter`, `:115` `make_spec`): the five routes and their read rows
- Reused: the workgroups a member reads (`src/agent_hub/attention/read.py:81` `readable_workgroups`) and the right of a member (`src/agent_hub/orgs/rights.py:168` `require`): who counts (invariant 2)
- Reused: the days of a request (`src/agent_hub/tasks/days.py:56` `zone_of`, `:93` `parse_day`, `:105` `day_start`): the reader's days (invariant 15)
- Reused: a sprint, its board and its unit (`src/agent_hub/workplan/store.py:231` `of_org`, `:239` `board_row`, `:109` `UNIT_SQL`) and sprint health's count over the readable workgroups (`src/agent_hub/workplan/health.py:40` `health_of`): the figures in the board's unit
- Reused: a topic of the organization (`src/agent_hub/tasks/fields.py:244` `topic_known`), a board's path (`src/agent_hub/boards/store.py:157` `parse_board`), a path's ID (`src/agent_hub/workgroups/routes.py:47` `path_id`) and a query's count (`src/agent_hub/events/routes.py:107` `parse_count`)
- Reused: the storage classes, bounds and backup rules (`src/agent_hub/storage/history.py:892` `CLASSES`, `src/agent_hub/storage/bounds.py:73` `BOUNDS`, `src/agent_hub/backup/tables.py:765` `EXCLUDED` (the derived tables not exported), `src/agent_hub/backup/rebuild.py:81` `NOT_PROJECTED`): the seven new tables
- Reused: the agent tool's switch check and machine zone (`src/agent_platform/work.py:51` `command`, `src/agent_platform/querydays.py:103` `machine_zone`) and the command shape of the sprints (`src/agent_platform/sprints.py:352` `_command`): `agent_platform.reports`
- Reused: one snapshot per request as the cost monitoring reads its overview (`src/agent_hub/costs/routes.py:71`, `SET TRANSACTION ISOLATION LEVEL REPEATABLE READ`): `agent_hub.reports.routes._read`, the scope's workgroups and their rows from one snapshot (invariant 2)
- Reused: the rule that a move keeps an own status valid in the target workflow (`src/agent_hub/workflows/status.py:94` `Place.keeps`): the projection does not decide it again
- Reused: the written row of a task (`src/agent_hub/tasks/fields.py:421` `_written`) and of a sub-task, which the job writes since #1957 (`src/agent_hub/workitems/follow.py:241` `step`, `:422` `changed` with `keep_status`): the kept status named in the move's audit row (`agent_hub.tasks.fields._kept_status`)
- Reused: the quota refusal of the error contract (`contracts/common.json`, `quota.scope` `sprint`, `topic` and `board`): `413 quota_exceeded` of a reader of more workgroups than a page can probe
- Added: the tables `report_cursor`, `report_task`, `report_topic`, `report_sprint_series`, `report_sprint`, `report_scope_wg`, `report_worklog` (migration `20261219174310_reports`); the job `reports.project`; the five routes and their read actions; the command `agent-hub reports-reset`; the agent tool's `report` group
- New: the job `reports.project`
  - Existing element: the job `audit.verify` (`src/agent_hub/audit/verification.py:244`)
  - Its different job: `audit.verify` checks the hashes of the chain and stores how far it came; `reports.project` applies the rows of seven actions to the report tables, and its cursor is how far they hold the audit
- New: `agent-hub reports-reset`
  - Existing element: `agent-hub rebuild-projections` (`src/agent_hub/backup/rebuild.py`)
  - Its different job: the rebuild computes every projection inside one transaction that locks every table it rebuilds; the reset only deletes the report tables and lets the job compute them again in its short steps, beside the running hub, since that computation takes minutes at production's audit (145 s per 2,000,000 rows)
- New: `hub.report_task`
  - Existing element: the task's row `hub.task`
  - Its different job: the task's row is the state every write and reader uses; `report_task` is what the audit said last of a task, the state the next audit row changes, rebuilt from the audit and read by no report

**Reused and added by WM-18** (pull request #1835; places as on its branch).

- Reused: the one capture form `CaptureForm` (`web/src/ui/screens/tasks/CaptureForm.tsx:141`) and its fields `TicketForm` (`web/src/ui/screens/tasks/TicketForm.tsx:40`)
  - For: "Create" from everywhere, no second form; the form gains type and parent (`CaptureWork.tsx`)
- Reused: the parent picker of the task page (`web/src/ui/screens/task/work/ParentField.tsx:111`, `ParentPicker`) with its query `parentQuery` (`web/src/core/work/parents.ts:47`)
  - For: the parent of the capture form; it takes a task not captured yet (`task` null)
- Reused: the key resolution `useKeyLookup` (`web/src/ui/screens/task/work/useKeyLookup.ts:32`), `typedKey` and `typedNumber` (`web/src/core/work/parents.ts:89`, `:81`)
  - For: a key and a number in the header search
- Reused: the hub's count grouped by a hub field, `GET /v1/orgs/{org}/tasks/counts` with `group`; its route `task_counts` (`src/agent_hub/tasks/routes.py:574`), the field `workgroup` (`src/agent_hub/tasks/query_fields.py:79`) it groups by, and the task list with `query`, `queryPage` (`web/src/core/work/children.ts:35`)
  - For: the number search in two requests at most
- Reused: the types a topic offers, `loadOffer` and `defaultOffer` (`web/src/core/work/offer.ts:61`, `:26`), `typeLabel` (`web/src/core/work/naming.ts:92`), the write of the hub fields `putFields` (`web/src/core/tasks/tickets.ts:302`)
  - For: the type of the capture form and the write of type and parent after the capture
- Reused: the topics `selectTopics` and `loadTopics` (`web/src/core/tasks/tickets.ts:517`, `:525`), the pull `pullEvents` (`web/src/core/tasks/pull.ts:46`), the sealed names `selectWorkNames` (`web/src/core/work/names.ts:92`), `useWorkNames` and `useWorkOn` (`web/src/ui/work/hooks.ts:44`, `:29`)
  - For: the list of topics, their key prefixes and the switch
- Changed: the check of invariant 16 `orgSealed` (`web/src/core/work/names.ts:116`) is now the yes-or-no form of the added `orgScope` (`web/src/core/work/names.ts:102`): one check, one source
  - For: `orgScope` tells `unknown` (the person or the verified log not read yet: the topics are loading) apart from `none` (no right on the organization's scope: no topic, never "loading"); every caller of `orgSealed` gets the same answer as before
- Reused: the discovery of routes, navigation entries and header items `servedRoutes`, `navEntries` and `headerItems` (`web/src/ui/router.tsx:36`, `web/src/ui/nav.ts:46`, `web/src/ui/registries/header-items.ts:15`), `WORK_ROUTE` and `workManagementOn` (`web/src/core/work/features.ts:51`, `:33`)
  - For: the routes, the entry "Topics" and the header item `work`, each behind the switch; the registry of a topic's views follows the same discovery
- Reused: the calm building blocks `Page` and `PageHead` (`web/src/ui/calm/Page.tsx:72`, `:27`), `OverviewList` (`web/src/ui/calm/Overview.tsx:158`), `FullListPage` with its search and its orders `SortDef` (`web/src/ui/calm/FullListPage.tsx:184`, `:40`), as the `sorts` of the children's full list order it (`web/src/ui/screens/task/work/ChildrenScreen.tsx:116`)
  - For: every new page and the full list of topics, ordered by name (the default) or by key prefix (`byPrefix`, `web/src/ui/screens/topics/TopicsScreen.tsx:54`)
- Reused: the calm overview `Overview` (`web/src/ui/calm/Overview.tsx:58`) with `total` and `allTo`, which renders the shared "Show all {n}" `calm.overview.show-all` (`web/src/core/i18n/lazy/calm.en.json:2`) with `formatNumber` (`web/src/core/i18n/format.ts:16`)
  - For: the landing page of the topics with more than ten (C3)
- Reused: the calm read state `ReadState` and `StaleFailure` (`web/src/ui/calm/ReadState.tsx:37`, `:83`): loading, a failed read with its reason and "Reload", a failed re-read above the rows that stay
  - For: the failed reads of the list of topics, its full list and the shell of a topic, through `readView` (`web/src/ui/screens/topics/hooks.ts:71`)
- Changed: the failure of the calm read state is its own part `Failed` (`web/src/ui/calm/ReadState.tsx:50`), which moves the focus to the page's heading when it goes while the focus is in it, for every page that uses it, its markup unchanged
  - For: the base left the focus of a "Reload" that read again to fall to the body
- Changed: `focusHeadingAfter` (`web/src/ui/a11y/focusHeading.ts:13`), added by this package, moved beside the other focus helpers for `ReadState`
  - Existing element: the focus handling of dialogs `useInitialFocus` (`web/src/ui/a11y/focus.ts:36`); the base has no helper that moves the focus after a page replaced another
  - Its different job: after "Reload" replaced the words of a failed read by the page, it focuses that page's heading once it rendered
- Reused: the plural form of the language, `Intl.PluralRules` (in `optionsForm`, `web/src/core/work/search.ts:49`) beside `formatNumber` (`web/src/core/i18n/format.ts:16`), as `web/src/ui/chat-items/session.tool.tsx:33` and `web/src/ui/claude-items/parts/common.tsx:21` choose `one` or `other`
  - For: the status of the header search ("1 result", "2 results"; no options have words of their own, without a count)
- Reused: the dialog `Sheet` and `DialogActions` (`web/src/ui/responsive/Sheet.tsx:40`, `:83`), `lazyScreen` (`web/src/ui/lazy/screen.tsx:53`), `ChunkBoundary` (`web/src/ui/lazy/ChunkBoundary.tsx:14`), `LiveRegion` (`web/src/ui/a11y/LiveRegion.tsx:14`)
  - For: the dialogs, the lazy parts and the announcements
- Reused: the sidebar's workgroups `SidebarWorkgroups` (`web/src/ui/responsive/Workgroups.tsx:24`) and the tab bar `TONES` and `useScrollCue` (`web/src/ui/screens/task/Tabs.tsx:21`, `:48`)
  - For: the look of the sidebar's topics and of the topic's page bar
- Reused: the part that names a task `TaskKey` and `taskWords` (`web/src/ui/work/TaskName.tsx:50`, `web/src/core/work/label.ts:32`), `writableWorkgroups` and `workgroupRows` (`web/src/core/tasks/send.ts:130`, `web/src/core/org/workgroups.ts:56`)
  - For: the search's option, the chosen parent and the workgroups of the dialog
- Added: the registry of a topic's views `topicViews` and `topicPath` (`web/src/ui/work/topicViews.tsx:51`, `:81`)
- Added: the topic pages `TopicsScreen` and `TopicsAllScreen` (`web/src/ui/screens/topics/TopicsScreen.tsx:106`, `:140`), `TopicShell`, `TopicViewsBar` and `useServedViews` (`web/src/ui/screens/topics/TopicShell.tsx:76`, `:40`, `:33`), `TopicSummary` (`web/src/ui/screens/topics/TopicSummary.tsx:13`)
- Added: the reads of the topic pages `useTopicList`, `readView` and `usePrefixes` (`web/src/ui/screens/topics/hooks.ts:35`, `:71`, `:80`), `useTopicView` (`web/src/ui/screens/topics/context.ts:19`)
- Added: the discovery files of the topic pages `routes` (`web/src/ui/screens/topics/routes.tsx:14`), `nav` and `topicsHidden` (`web/src/ui/screens/topics/nav.ts:16`, `:11`), the summary as a view `topicViews` (`web/src/ui/screens/topics/topic-views.ts:7`)
- Added: `answerInDoubt` (`web/src/core/tasks/send.ts:104`) beside `sendErrorCode`
  - For: one rule which failure of `POST /v1/tasks` may have created its task, for the capture form with and without the switch
- Added: the step `onPosting` (`web/src/core/tasks/send.ts:536`, `:541`) of `sendTask`, the moment the request goes, and a `choose` (`web/src/ui/composer/HandlingChoice.tsx:30`) of `useHandling` that takes the choice back with `null`
  - For: `answerInDoubt` knows whether the request went; "Try again with the old input" restores no choice when none was made
- Changed: the one capture form hands its capture to its owner as one state machine, `CaptureDraft`, `draftTask` and `CaptureSettled` (`web/src/ui/screens/tasks/CaptureForm.tsx:107`, `:121`, `:126`), through its `onKeep` (`CaptureForm`, `web/src/ui/screens/tasks/CaptureForm.tsx:141`)
  - For: driven by the request's own steps from the moment it goes, also after the form went, the owner "Create" (`CreateButton`, `web/src/ui/work/HeaderWork.tsx:311`) offers a lost request or a captured task whose writes failed when its dialog opens, in the organization it was made in, and says a capture still on its way
- Added: `SidebarTopics` (`web/src/ui/work/SidebarTopics.tsx:30`), the header item `WorkActions` (`web/src/ui/shell/header/work.tsx:15`), `SearchBox` and `HeaderWork` (`web/src/ui/work/HeaderWork.tsx:96`, `:368`), `CreateDialog` (`web/src/ui/work/CreateDialog.tsx:44`), `CaptureWork` (`web/src/ui/screens/tasks/CaptureWork.tsx:89`)
- Added: `keepCapture` (`web/src/ui/work/HeaderWork.tsx:298`), the rule of "Create" that takes a step of a request only into a draft of that request
- Added: `classifySearch`, `overviewSearchPath`, `optionsForm` and `findByNumber` (`web/src/core/work/search.ts:32`, `:43`, `:49`, `:84`), `capturePreset`, `presetFirst` and `captureFields` (`web/src/core/work/capture.ts:35`, `:60`, `:78`)
- Added: the reads of every visit `readTopics` and `readTopicKeys` (`web/src/core/tasks/tickets.ts:531`, `web/src/core/work/names.ts:132`), the lazy text area `worknav` (`web/src/core/i18n/lazy/worknav.ts:11`)
- New beside an existing element: the header search
  - Existing element: the title search of the task overview (`web/src/ui/screens/tasks/OverviewScreen.tsx`, 06-web.md §5.1a)
  - Its different job: the header search jumps to one task from anywhere (a key, a number) and leads a title to the overview's search; the overview's search filters that page's list

**Reused and added by WM-22** (pull request #2179; places as on its branch).

- Reused: the hub's timeline of WM-09 (`GET /v1/orgs/{org}/topics/{topic}/timeline`), read with the reader's zone `readerZone`, `servedZone`, `markRefused` and `zoneRefused` (`web/src/core/work/zone.ts:36`, `:59`, `:51`, `:41`), its rows and readers stored with `putTasks`, `isTaskRow` and `putListReaders` (`web/src/core/store/slices/tasks.ts:371`, `:249`, `web/src/core/work/reader.ts:67`)
  - For: the timeline's read, the same zone rule as every read of the per-reader object
- Reused: the one write of the hub fields `putFields` and `WorkFields` (`web/src/core/tasks/tickets.ts:302`, `:170`), on the task page through `useFieldWrite` (`web/src/ui/screens/task/work/useFieldWrite.ts:20`) with `DetailItem`, `refusedText` and `useTaskWords` (`web/src/ui/screens/task/work/parts.tsx:60`, `:39`, `:17`)
  - For: the dates of a moved bar, of the section "Dates" and of "Create"; `WorkFields` gains `start_date` and `due_date`
- Reused: the one drag and drop of WM-06 `useDragDrop`, `DragHandle`, `dropZone`, `PendingMark`, `Refusal`, `RefusalBox`, `Announcer` and `refusalText` (`web/src/ui/work/DragDrop.tsx:146`, `:419`, `:404`, `:742`, `:785`, `:827`, `:737`, `:393`) with `placeOf` and `refusalOf` (`web/src/core/work/dnd.ts:76`, `:84`)
  - For: moving a bar or its due date, the days of the period as its places; no second behaviour
- Reused: the shared parts `Progress` (`web/src/ui/work/Progress.tsx:48`), `TaskKey` (`web/src/ui/work/TaskName.tsx:50`), `taskWords` (`web/src/core/work/label.ts:32`),
  `RowTypeIcon` (`web/src/ui/work/TicketParts.tsx:21`), `useReader` (`web/src/ui/work/hooks.ts:127`), `selectRowsOf` (`web/src/core/work/children.ts:78`), `useOrgView`, `useTitle` and `useTitles` (`web/src/ui/screens/tasks/hooks.ts:28`, `:44`, `:127`)
  - For: a row of the timeline and of its full list: the key before the title, the type, the overdue state and the progress of the children, the writer's right
- Reused: the calm building blocks `Page` and `PageHead` (`web/src/ui/calm/Page.tsx:72`, `:27`), `ReadState` and `StaleFailure` (`web/src/ui/calm/ReadState.tsx:37`, `:83`), `FullListPage` (`web/src/ui/calm/FullListPage.tsx:184`), `ToggleGroup` (`web/src/ui/responsive/ToggleGroup.tsx:24`), `FailedRead` (`web/src/ui/screens/task/work/TaskOfPage.tsx:24`)
  - For: the timeline, its zoom, its failed reads and its full list
- Reused: the extension point of a topic's views `topicViews` (`web/src/ui/work/topicViews.tsx:51`) with `useTopicView` (`web/src/ui/screens/topics/context.ts:19`),
  the detail column's `DETAIL_SECTIONS` (`web/src/ui/screens/task/work/DetailColumn.tsx:127`), the capture form `CaptureForm` and `CaptureWork` (`web/src/ui/screens/tasks/CaptureForm.tsx:141`, `web/src/ui/screens/tasks/CaptureWork.tsx:89`) with `captureFields` (`web/src/core/work/capture.ts:78`), the closed list ids `LIST_IDS` (`web/src/core/lists/ids.ts:3`)
  - For: the view `timeline`, the section `dates`, the dates of "Create" (`captureFields` takes them, `captureDatesProblem` at `web/src/ui/screens/tasks/CaptureWork.tsx:288` holds the capture while they are out of order) and the list id `topic.timeline`
- Changed: the look of a button and a field of the time section `BUTTON` and `FIELD` (`web/src/ui/screens/task/work/TimeField.tsx:73`, `:75`) are exported, unchanged
  - For: the section "Dates" in the same look as the section beside it, no copy
- Added: the calendar days `isDay`, `dayNumber`, `addDays`, `daysBetween`, `weekday`, `formatDay`, `formatMonth`, `fieldDay` and `datesProblem` (`web/src/core/work/days.ts:16`, `:22`, `:33`, `:36`, `:39`, `:42`, `:71`, `:55`, `:62`)
- Added: the timeline's read and writes `timelineOf`, `timelinePath`, `loadTimeline`, `windowOf`, `movedDates`, `ownDates` and `writeDates` (`web/src/core/work/timeline.ts:109`, `:149`, `:163`, `:193`, `:199`, `:208`, `:214`)
- Added: the timeline `TimelineScreen`, `useTimelinePage`, `TimelineChart`, `Arrows` and `measureArrows` (`web/src/ui/screens/timeline/TimelineScreen.tsx:248`, `:190`, `:456`, `:989`, `:958`),
  its parts `shownSpan`, `placeSpan`, `ticksOf` and `spanWords` (`web/src/ui/screens/timeline/TimelineScreen.tsx:111`, `:137`, `:153`, `:168`), its full list `TimelineAllScreen` (`web/src/ui/screens/timeline/TimelineAllScreen.tsx:115`),
  the discovery files `routes` and `topicViews` (`web/src/ui/screens/timeline/routes.tsx:13`, `web/src/ui/screens/timeline/topic-views.ts:7`), the lazy text area `timeline` (`web/src/core/i18n/lazy/timeline.ts`)
- Added: the section `DatesSection` (`web/src/ui/screens/task/work/DatesField.tsx:25`)
- Added: the data of the tests `seedTimeline` (`web/e2e/helpers/work.ts:208`) and of the volume gate `timeline` (`scripts/hub_test_volume.py:1471`)

**Reused and added by WM-11b** (pull request #2056; places as on its branch).

- Reused: the parser of WM-11a, `parsedQuery` and `isProblem` (`web/src/core/query/search.ts:118`, `:129`), with its tokens `tokens` and operators `COMPARE` (`web/src/core/query/parse.ts:167`, `:44`)
  - For: whether a search text is a query, and the refusal of a text that is none
- Reused: the query of the task overview `useQuery` (`web/src/ui/screens/tasks/useQuery.ts:39`), its words of a refusal `useProblemText` (`web/src/ui/screens/tasks/QueryBar.tsx:52`) and the query field's key in the fragment `QUERY_TEXT_KEY` (`web/src/core/calm/query.ts:14`)
  - For: a query resolved with the organization's names and its keys as the query field resolves it, said in the query field's words, and led to that field
- Reused: the reads of the names `loadTopics` (`web/src/core/tasks/tickets.ts:525`), `loadLabels` (`web/src/core/tasks/labels.ts:83`), `loadFieldDefs` (`web/src/core/tasks/fields.ts:237`),
  `loadWorkNames` and `loadResolutionNames` (`web/src/core/work/names.ts:125`, `:186`), the shared pull `pullOnce` (`web/src/core/tasks/pull.ts:91`) of `PROFILE_KINDS` (`web/src/core/tasks/directory.ts:27`),
  and the verified log `useOrgView` (`web/src/ui/screens/tasks/hooks.ts:28`)
  - For: whether the names a query reads are read (`useNamesRead`), each read shared with the query field, no read of its own
- Reused: the search of WM-18, `SearchBox` with its listbox, status and `LiveRegion` (`web/src/ui/work/HeaderWork.tsx:191`, `web/src/ui/a11y/LiveRegion.tsx:14`), `overviewSearchPath` and `optionsForm` (`web/src/core/work/search.ts:85`, `:96`)
  - For: the option of a query, the refusal in the status and its announcement, the title search of a refused or an unmarked query, the first option of an unmarked one
- Changed: `SearchText` and `classifySearch` (`web/src/core/work/search.ts:32`, `:71`): the fifth kind `query`, with `marked`; a key, a number and a title keep their search
- Added: `queryMarked` with `MARK_WORDS` (`web/src/core/work/search.ts:56`, `:49`), `overviewQueryPath` (`web/src/core/work/search.ts:90`)
- Added: `useNamesRead` with `NamesRead` (`web/src/ui/work/HeaderWork.tsx:122`, `:112`), `QueryResolver` with `Resolution` (`web/src/ui/work/HeaderWork.tsx:162`, `:147`), mounted only while the text is a query the parser takes, so the names are read for a query alone
- Added: the texts `search.query`, `search.query-refused`, `search.query-unread` and `search.query-unverified` of the area
  `worknav` (`web/src/core/i18n/lazy/worknav.en.json:29`, `web/src/core/i18n/lazy/worknav.de.json:29`); changed: `search.placeholder` (`web/src/core/i18n/lazy/worknav.en.json:30`)

**Reused and added by WM-19a** (pull request #2180; places as on its branch).

- Reused: the sealed events of the organization, `changeOrgEvent`, `readKindToStart`, `newestByRef` and `refLocked` (`web/src/core/tasks/org-events.ts:308`, `:219`, `:408`, `:273`)
  - For: a name read to the start at every visit, the newest name of a row, a locked name said in words, a rename that reads the newest name first
- Reused: `RESOLUTION_KIND`, `TYPE_KIND` and `orgScope` (`web/src/core/work/names.ts:137`, `:22`, `:102`), the own types `ownTypes` (`web/src/core/work/types.ts:16`) and `putTypes` (`web/src/core/store/slices/work.ts:53`)
  - For: the kinds of the names, the reader without the organization's scope (invariant 16), and the store's own types every type icon reads, filled by the page's read
- Reused: the codes `ICONS`, `COLORS` and `LEVELS` (`web/src/core/work/codes.ts:31`, `:52`, `:15`) and the drawings `TypeIcon`, `IconOfCode` and `COLOR_TEXT` (`web/src/ui/work/TypeIcon.tsx:52`, `:78`, `:22`)
  - For: the choice of a type's level, icon and colour and the icons of the rows
- Reused: the calm building blocks `Page` and `PageHead` (`web/src/ui/calm/Page.tsx:72`, `:27`), `Overview` and `OverviewList` (`web/src/ui/calm/Overview.tsx:58`, `:158`), `FullListPage` (`web/src/ui/calm/FullListPage.tsx:184`), `ReadState` and `StaleFailure` (`web/src/ui/calm/ReadState.tsx:37`, `:83`)
  - For: the landing pages with ten rows at most, the full lists with their search, the failed read and "Reload", the row's actions
- Reused: the one dialog `Sheet` and `DialogActions` (`web/src/ui/responsive/Sheet.tsx:40`, `:83`), `useOrgView` (`web/src/ui/screens/tasks/hooks.ts:28`), `useReason` (`web/src/ui/settings/sections/github/reason.ts:10`), `workManagementOff` and `WORK_ROUTE` (`web/src/core/work/features.ts:36`, `:51`), `lazyScreen` (`web/src/ui/lazy/screen.tsx:53`)
  - For: the dialogs of a type and a resolution, whether the person is an admin, a refusal in words, the switch, the pages as lazy chunks
- Changed: `ActionGroup` and `ActionGroupProps` (`web/src/ui/calm/ActionGroup.tsx:103`, `:24`) with the added opt-in `flipUp` and `opensUp`, `clippingFrame` and `MENU_GAP` (`web/src/ui/calm/ActionGroup.tsx:81`, `:96`, `:71`): an opted-in menu opens above its button where below it the bottom navigation, the viewport or the clipping frame would cover it
- Changed: `RowMenu` and `RowMenuProps` (`web/src/ui/calm/RowMenu.tsx:25`, `:15`), which pass `flipUp` on; only the rows of these pages set it, every other menu opens below as before
- Added: `parseResolutionRows`, `parseIssueTypes`, `readResolutions`, `readIssueTypes`, `readConfigNames` (`web/src/core/work/config.ts:81`, `:94`, `:125`, `:134`, `:147`), `ConfigName`, `configName`, `configNames`, `checkedName`, `writeConfigName` (`web/src/core/work/config.ts:153`, `:160`, `:170`, `:179`, `:186`)
- Added: `putResolution`, `putIssueType`, `archiveConfig`, `nextPosition`, `moveWrites`, `CONFIG_KIND` (`web/src/core/work/config.ts:197`, `:218`, `:232`, `:255`, `:268`, `:283`), `RESOLUTIONS_LIVE_MAX` and `TYPES_LIVE_MAX` (`web/src/core/work/config.ts:38`, `:39`)
- Added: `CONFIG_ROWS_MAX`, `POSITION_MAX`, `NAME_MAX` (`web/src/core/work/config.ts:34`, `:42`, `:45`), `ResolutionRow`, `BuiltInRow`, `OwnTypeRow`, `IssueTypes`, `TypeFields` (`web/src/core/work/config.ts:48`, `:55`, `:62`, `:71`, `:211`)
- Added: `useConfigPage`, `ConfigPage`, `ConfigRead`, `readView`, `useConfigNames` (`web/src/ui/screens/work-config/hooks.ts:41`, `:27`, `:22`, `:83`, `:93`), `nameText`, `Notice`, `NoticeLine`, `NotOpen` (`web/src/ui/screens/work-config/parts.tsx:28`, `:34`, `:47`, `:90`)
- Added: `writeCode`, `NAME_LOCKED`, `INPUT`, `SECTION`, `SECTION_TITLE` (`web/src/ui/screens/work-config/parts.tsx:13`, `:18`, `:21`, `:24`, `:25`)
- Added: `IssueTypesScreen`, `IssueTypesAllScreen`, `TypeDialog`, `useTypes`, `TypeRow` (`web/src/ui/screens/work-config/IssueTypesScreen.tsx:437`, `:539`, `:130`, `:348`, `:79`), `ResolutionsScreen`, `ResolutionsAllScreen`, `ResolutionDialog`, `useResolutions`, `ResolutionRowView` (`web/src/ui/screens/work-config/ResolutionsScreen.tsx:355`, `:449`, `:100`, `:233`, `:72`)
- Reused: the rule that hides a page of work management of the organization, `topicsHidden` (`web/src/ui/screens/topics/nav.ts:11`)
  - For: the two entries, hidden while the switch is off and for a reader without the organization's scope (invariant 16)
- Added: `nav` (`web/src/ui/screens/work-config/nav.ts:9`), `routes` (`web/src/ui/screens/work-config/routes.tsx:14`), the texts of the area workconfig, from `not-open` on (`web/src/core/i18n/lazy/workconfig.en.json:2`, `web/src/core/i18n/lazy/workconfig.de.json:2`) and `page.issue-types` (`web/src/core/i18n/catalog/shell.en.json:57`)

**Reused and added by WM-25a** (pull request #2181; places as on its branch).

- Reused: the table's filters `ColumnFilter` and `RangeFilter` (`web/src/core/tasks/table.ts:123`, `:130`) and the columns the hub filters already `HUB_COLUMNS` (`web/src/core/tasks/table.ts:55`)
- Changed: the check of a range `checkRange` (`web/src/core/tasks/table.ts:183`) takes the mode of the page: a day of a range the hub evaluates is one of the hub's years, `isDay` (`web/src/core/work/days.ts:16`)
- Changed: the saving of a view `namedBody` (`web/src/core/tasks/views.ts:418`) checks with the mode of the person, `rangeMode` (`web/src/core/tasks/views.ts:46`) with the switch `workManagementOn` (`web/src/core/work/features.ts:33`)
  - For: which ranges have a bound the hub takes, so a range with a problem narrows nothing there either and the hub never refuses a bound the browser took
- Changed: the zones the hub refused, `markRefused` (`web/src/core/work/zone.ts:55`), now tell the page; added `onRefused`, `refusedCount` and `ownZone` (`web/src/core/work/zone.ts:63`, `:71`, `:78`) and the hook `useRangeMode` (`web/src/ui/screens/tasks/useRangeMode.ts:13`), a module of the lazy table screens so the table's core stays out of the initial chunk
  - For: a day range sent only while the requests name the browser's own zone, and read again without it once the hub refused the zone
- Reused: the query of the task overview `useQuery` (`web/src/ui/screens/tasks/useQuery.ts:39`) with its hub part, the list key `withQuery` (`web/src/core/tasks/filters.ts:73`) and the hub's parameter of a key `hubQueryOf` with `OPEN` (`web/src/core/tasks/filters.ts:213`, `:63`)
  - For: the ranges joined with the query field's hub part into the one key of the list and of the counters, measured as sent
- Reused: the list `listTarget` (`web/src/core/tasks/list.ts:59`), the counters `countsTarget` (`web/src/core/tasks/counts.ts:82`), the reader's zone `readWithZone` (`web/src/core/work/zone.ts:102`) and the switch `workManagementOn` (`web/src/core/work/features.ts:33`)
  - For: the ranges sent with the list's own order and the reader's zone while the switch is on, no target of its own
- Added: `HUB_RANGE_FIELDS`, `hubRange`, `HubRangeMode`, `hubRangeMode`, `toHub`, `hubRangeClauses` and `withTableQuery` (`web/src/core/tasks/table.ts:329`, `:336`, `:341`, `:344`, `:348`, `:357`, `:380`)
- Added: `TREE_TEXT_MAX`, `TREE_DEPTH_MAX`, `TREE_LEAVES_MAX`, `measure`, `joined`, `hubRangesFit` and `leftToHub` (`web/src/core/tasks/table.ts:390`, `:391`, `:392`, `:395`, `:412`, `:435`, `:449`)
  - For: the ranges sent only within the bounds of a hub tree, else kept in the browser, the day ranges only in the browser's own zone, and a range of a day the hub does not take narrowing nothing
- Changed: `OverviewScreen` (`web/src/ui/screens/tasks/OverviewScreen.tsx:258`), the mode of its ranges, its list key, whether the ranges are sent with "only open tasks" counted and the browser's filters (lines 392, 395, 398 and 405 of the file)
- Changed: `TableView` (`web/src/ui/screens/tasks/TableView.tsx:1023`), its browser's filters (lines 1040 to 1056) and the mark of a range (lines 606 and 721)
  - For: a range the hub applies is filtered in the browser no more

**Reused and added by WM-19b** (pull request #2182; places as on its branch).

- Reused: WM-19a's page parts `useConfigPage` (`web/src/ui/screens/work-config/hooks.ts:41`), `NoticeLine`, `NotOpen`, `writeCode`, `NAME_LOCKED`, `INPUT`, `SECTION`, `SECTION_TITLE` (`web/src/ui/screens/work-config/parts.tsx:47`, `:90`, `:13`, `:18`, `:21`, `:24`, `:25`)
- Reused: WM-19a's reads `readIssueTypes`, `configName` (`web/src/core/work/config.ts:134`, `:160`) with `BuiltInRow`, `OwnTypeRow`, `IssueTypes` (`web/src/core/work/config.ts:55`, `:62`, `:71`)
  - For: the read with the hold until the re-read and the reload after a write, the line that says what an action did, the reader without the organization's scope, a refusal and a locked key in words, the rows of the types
- Reused: the opt-in `flipUp` of `RowMenu` (`web/src/ui/calm/RowMenu.tsx:25`), unchanged
  - For: a type's row menu that opens above where below it would be covered
- Reused: the sealed events `changeOrgEvent`, `readKindToStart`, `refLocked` (`web/src/core/tasks/org-events.ts:308`, `:219`, `:273`), `kindOf` (`web/src/core/store/slices/events.ts:73`), `memoize` (`web/src/core/store/selectors.ts:12`), `SendError` (`web/src/core/tasks/send.ts:78`) and the kinds `TOPIC_KEY_KIND`, `TYPE_KIND`, `WORKFLOW_KIND` (`web/src/core/work/names.ts:21`, `:22`, `:23`)
  - For: the prefix written as the agent tool writes it, the names of the workflows, the own types and the topics' keys read to the start
- Changed: the sidebar's check of a key body `topicKey` (`web/src/core/work/names.ts:53`) is now the added `topicKeyBody` with `FORMER_MAX` (`web/src/core/work/names.ts:210`, `:205`), the agent tool's `taskkeys.fits` (the two fields only, former prefixes each once), shared with the settings: one check of a key body
  - For: the sidebar, the settings and the agent tool take the same newest body in form of a topic's key
- Reused: the topic's shell `TopicShell` (`web/src/ui/screens/topics/TopicShell.tsx:76`), `useTopicView` (`web/src/ui/screens/topics/context.ts:19`) and the extension point `TopicView`, `topicViews` (`web/src/ui/work/topicViews.tsx:22`, `:51`)
  - For: the view "Settings" in the topic's page bar and the full list framed like a view
- Reused: `Overview`, `OverviewList` (`web/src/ui/calm/Overview.tsx:58`, `:158`), `FullListPage` (`web/src/ui/calm/FullListPage.tsx:184`), `TimeLabel` (`web/src/ui/calm/TimeLabel.tsx:43`), `Sheet`, `DialogActions` (`web/src/ui/responsive/Sheet.tsx:40`, `:83`)
- Reused: `TypeIcon`, `IconOfCode`, `COLOR_TEXT` (`web/src/ui/work/TypeIcon.tsx:52`, `:78`, `:22`), `useOrgView` (`web/src/ui/screens/tasks/hooks.ts:28`), `WORK_ROUTE` (`web/src/core/work/features.ts:51`), `lazyScreen` (`web/src/ui/lazy/screen.tsx:53`)
  - For: ten rows at most with "Show all", the full list with its search, the time of the start of the numbers, the dialogs, the icons of the rows, whether the person is an admin, the switch, the view and the full list as lazy chunks
- Added: `TOPIC_TYPES_MAX` (`web/src/core/work/topic-settings.ts:31`), `TopicKeys`, `TopicWork`, `WorkflowFacts`, `TopicTypeEntry`, `TopicTypes` (`web/src/core/work/topic-settings.ts:34`, `:41`, `:47`, `:56`, `:64`)
- Added: `parseTopicWork`, `parseWorkflowFacts`, `parseTopicTypes`, `readTopicWork`, `readWorkflowFacts`, `readTopicTypes`, `putTopicTypes`, `readTopicSettingsNames` (`web/src/core/work/topic-settings.ts:76`, `:91`, `:105`, `:124`, `:134`, `:144`, `:154`, `:169`)
- Added: `TopicKey`, `keysOf`, `topicKey`, `prefixHolders`, `checkedPrefix`, `nextKeyBody`, `writeTopicKey` (`web/src/core/work/topic-settings.ts:175`, `:184`, `:206`, `:214`, `:225`, `:233`, `:247`)
  - For: one reader of the topics' keys - the newest body in form, a key that cannot be opened locked - for the view, the prefixes other topics hold or held and the next key written
- Added: `BUILT_IN_TYPES`, `defaultEntries`, `baseEntries`, `sameType`, `offersCounted`, `offersLikeNoList`, `withHidden`, `withMoved`, `addable`, `withAdded` (`web/src/core/work/topic-settings.ts:256`, `:260`, `:273`, `:278`, `:283`, `:290`, `:296`, `:307`, `:322`, `:327`)
- Added: `TypesAction`, `AppliedAction`, `applyAction`, `applyToHeld` (`web/src/core/work/topic-settings.ts:333`, `:340`, `:347`, `:377`)
  - For: an action on the list applied by its type to the list the hub holds right before the write
- Added: `typesPath`, `SettingsRead`, `readTopicSettings`, `EntryRow`, `useTopicSettings` (`web/src/ui/screens/topic-settings/TopicSettingsScreen.tsx:76`, `:79`, `:88`, `:119`, `:158`)
- Added: `KeyDialog`, `AddDialog`, `TopicSettingsScreen`, `TopicTypesAllScreen` (`web/src/ui/screens/topic-settings/TopicSettingsScreen.tsx:273`, `:391`, `:446`, `:574`)
- Added: `topicViews` (`web/src/ui/screens/topic-settings/topic-views.ts:7`), `routes` (`web/src/ui/screens/topic-settings/routes.tsx:13`), the texts of the area topicconfig, from `title` on (`web/src/core/i18n/lazy/topicconfig.en.json:2`, `web/src/core/i18n/lazy/topicconfig.de.json:2`)
- Added: `view.settings` of the area worknav (`web/src/core/i18n/lazy/worknav.en.json:5`, `web/src/core/i18n/lazy/worknav.de.json:5`)

**Reused and added by WM-19d** (pull requests #2551 and #2615; places as on the branch of #2615).

- Reused: WM-19a's page parts `useConfigPage`, `readView` (`web/src/ui/screens/work-config/hooks.ts:41`, `:84`), `NoticeLine`, `writeCode`, `NAME_LOCKED`, `INPUT`, `SECTION`, `SECTION_TITLE`, `Notice` (`web/src/ui/screens/work-config/parts.tsx:47`, `:13`, `:18`, `:21`, `:24`, `:25`, `:34`), unchanged
  - For: the section's read with the names to the start at every visit and after every write, the line that says what a save did, a refused and a locked name in words
  - The board's name is checked by `checkedBoardName` of its own since #2615, which counts characters as the contract of `board.profile` does; `checkedName` of WM-19a is left as it is for the other names
- Reused: the sealed events `changeOrgEvent`, `refEntries`, `refLocked` (`web/src/core/tasks/org-events.ts:308`, `:379`, `:273`), `SendError` (`web/src/core/tasks/send.ts:80`), `selectWorkNames` (`web/src/core/work/names.ts:95`), `isCategory` (`web/src/core/work/codes.ts:64`), `uuid7` (`web/src/core/encoding/ids.ts:14`)
  - For: the profile written over its newest event, the names of the statuses, the ID of a new board, column and quick filter
- Reused: the query parser `parse`, `QueryError` (`web/src/core/query/parse.ts:460`, `:101`) of WM-11, unchanged
  - For: a quick filter checked as the board's view takes it, without an order
- Reused: `Overview`, `OverviewList` (`web/src/ui/calm/Overview.tsx:58`, `:158`), `ReadState` (`web/src/ui/calm/ReadState.tsx:37`), `RowMenu` with `flipUp` (`web/src/ui/calm/RowMenu.tsx:25`), `Sheet`, `DialogActions` (`web/src/ui/responsive/Sheet.tsx:40`, `:83`)
- Reused: `useReason` (`web/src/ui/settings/sections/github/reason.ts:10`), `HubError` (`web/src/core/net/signedFetch.ts:59`), `isRecord` (`web/src/core/registry.ts:50`)
- Reused: the end-to-end suite's `setUp`, `picture`, `checks` and `calmCheck` of WM-19b (`web/e2e/topic-settings.spec.ts`, `web/e2e/volume/calm.ts`) and `writeOrgEvent` (`web/e2e/helpers/work.ts:43`)
  - For: the flow of the section against the hub test server and the pictures of its design acceptance
- Added: `BOARD_KIND` (`web/src/core/work/names.ts:26`), the one name of the kind `board.profile` beside the lists of all kinds
- Added: `MODES`, `SWIMLANES`, `UNITS`, `LIVE_BOARDS`, `LIVE_COLUMNS`, `STORED_COLUMNS`, `WIP_MAX`, `QUICK_FILTERS_MAX`, `QUERY_MAX` (`web/src/core/work/boards.ts:35`, `:36`, `:37`, `:44`, `:45`, `:46`, `:47`, `:49`, `:50`)
- Added: `BoardColumn`, `Board`, `boardOf`, `TopicBoards`, `boardsOf`, `readTopicBoards`, `BoardBody`, `putBoard` (`web/src/core/work/boards.ts:66`, `:73`, `:97`, `:123`, `:129`, `:145`, `:163`, `:174`)
  - For: one form of a board's answer for the settings and the status board of WM-20
- Added: `liveKeys`, `templateKeys`, `BoardSettings`, `newBoardBody`, `settingsBody` (`web/src/core/work/boards.ts:187`, `:192`, `:198`, `:206`, `:228`)
- Added: `ColumnsDraft`, `columnsDraft`, `withColumnMoved`, `withPlacement`, `withColumnAdded`, `withColumnArchived`, `checkedWip`, `columnsBody` (`web/src/core/work/boards.ts:250`, `:257`, `:275`, `:285`, `:292`, `:300`, `:312`, `:336`)
  - For: the columns of a board edited and sent whole, every stored column named, an archived one never restored
- Added: `characters`, `checkedBoardName` (`web/src/core/work/boards.ts:322`, `:329`)
  - For: a name and a query counted in characters (code points), as the contract of `board.profile` counts them
- Added: `QuickFilter`, `BoardProfile`, `parseBoardProfile`, `HeldProfile`, `boardProfile`, `profileBody`, `writeBoardProfile`, `checkedFilter` (`web/src/core/work/boards.ts:371`, `:378`, `:396`, `:418`, `:423`, `:435`, `:454`, `:535`)
  - For: one reader of a board's sealed profile - the newest body in form, one that cannot be opened locked - for the settings and the status board
- Added: `Unchanged`, `changedColumnNames`, `sameFilter`, `changedFilters`, `sameFilters` (`web/src/core/work/boards.ts:448`, `:479`, `:497`, `:504`, `:529`)
  - For: a profile written over the newest one read at the save with only the names and filters a dialog changed, and nothing sealed when the newest one already is what the write asks
- Added: `BoardsSection`, `SettingsDialog`, `ColumnsDialog`, `FiltersDialog`, `Failure` (`web/src/ui/screens/topic-settings/BoardsSection.tsx:191`, `:419`, `:652`, `:889`, `:333`), the texts of the area topicconfig from `boards.title` on (`web/src/core/i18n/lazy/topicconfig.en.json:58`, `web/src/core/i18n/lazy/topicconfig.de.json:58`)
- Added: `UNSURE`, `ADDED_UNSURE`, `NAME_FAILED`, `sameSettings`, `saveCode`, `MEANWHILE`, `mayHaveArrived`, `putChange` (`web/src/ui/screens/topic-settings/BoardsSection.tsx:93`, `:97`, `:100`, `:102`, `:106`, `:114`, `:122`, `:127`)
  - For: a board changed or archived meanwhile said with "Reload", a change repeated after a lost answer said as maybe saved, a new board saved again with settings its unanswered `PUT`s did not send said as maybe not holding them, and settings stored while the name was not said as saved
- Added: `HubBoard`, `hubBoards` and the test "the boards of a topic" (`web/e2e/topic-settings.spec.ts:215`, `:225`, `:231`), the design acceptance `docs/platform/design-acceptance/WM-19d/`
  - For: the hub's stored board read back after each write of the flow, and another writer's change of a board

**Reused and added by WM-15a** (pull request #2241; places as on its branch).

- Reused: WM-19a's page parts `readView`, `ConfigPage` (`web/src/ui/screens/work-config/hooks.ts:84`, `:27`), `NoticeLine`, `NotOpen`, `writeCode`, `NAME_LOCKED`, `INPUT`, `SECTION`, `SECTION_TITLE`, `Notice` (`web/src/ui/screens/work-config/parts.tsx:47`, `:90`, `:13`, `:18`, `:21`, `:24`, `:25`, `:34`)
  - For: the line that says what an action did, the notice of a new rule taking the focus too; the reader without the organization's scope; a refused and a locked name in words
- Changed: `useConfigPage` (`web/src/ui/screens/work-config/hooks.ts:41`), which gives no answer while the reader's verified log denies the organization's scope, also after a read
  - For: the read of the rules with their names to the start at every visit, kept while a re-read runs, and nothing of it kept once the scope is lost (point 16), on every page of work management that uses it
- Reused: `focusHeadingAfter` (`web/src/ui/a11y/focusHeading.ts:13`), unchanged
  - For: a control that goes while it has the focus hands it on to the page's heading, as the calm read state's "Reload" does
- Reused: the sealed events `changeOrgEvent`, `readKindToStart`, `refLocked`, `newestByRef` (`web/src/core/tasks/org-events.ts:308`, `:219`, `:273`, `:408`)
  - For: the name and description of a rule written as the agent tool writes them, read to the start, a newest event this browser cannot open refused
- Reused: the names `selectWorkNames`, `selectMoveNames` (`web/src/core/work/names.ts:92`, `:182`), `readTopics`, `selectTopics` (`web/src/core/tasks/tickets.ts:531`, `:517`), `useOrgView` (`web/src/ui/screens/tasks/hooks.ts:28`), `personName` (`web/src/ui/names/names.tsx:16`)
- Reused: `PROFILE_KINDS`, `selectDirectory` (`web/src/core/tasks/directory.ts:27`, `:195`), `pullEvents` (`web/src/core/tasks/pull.ts:46`)
  - For: the members' and workgroups' names read again at every visit and after every write, never once per sign-in as `useDirectory` (`web/src/ui/screens/tasks/hooks.ts:36`) pulls them
- Added: `readWorkNames`, `readResolutionNames` (`web/src/core/work/names.ts:132`, `:200`), beside `loadWorkNames` and `loadResolutionNames`, which pull once per sign-in
  - For: the names a rule names read again at every visit and after every write, as the topics' pages read theirs (06-web.md section 12.2a)
- Reused: `readTopicKeys` (`web/src/core/work/names.ts:139`), unchanged
  - For: the key prefixes of the runs' tasks read again at every visit of the full list of runs, never only once per sign-in as `TaskKey` pulls them (`loadWorkNames`)
- Reused: `workgroupLabel` (`web/src/ui/screens/tasks/FirstTask.tsx:21`), `readableWorkgroups` (`web/src/core/tasks/overview.ts:32`), `selectTitle` (`web/src/core/tasks/directory.ts:255`), `TaskKey` (`web/src/ui/work/TaskName.tsx:50`)
  - For: a rule's topic, people, statuses and resolutions by their names, the workgroups whose runs the reader reads, and a run's task by its key and title
- Reused: `quoted` (`web/src/core/query/complete.ts:45`), unchanged
  - For: a value of a condition written as the query field writes it, one bare word or quoted
- Reused: the topic's shell `useTopicView` (`web/src/ui/screens/topics/context.ts:19`), `TopicView`, `topicPath` (`web/src/ui/work/topicViews.tsx:22`, `:81`), `topicsHidden` (`web/src/ui/screens/topics/nav.ts:11`)
  - For: the view "Automation" in the topic's page bar, its full list framed like a view, and the entry of the category "Organization" hidden as every page of work management
- Reused: `Overview`, `OverviewList`, `OVERVIEW_LIMIT` (`web/src/ui/calm/Overview.tsx:58`, `:158`, `:19`), `FullListPage` (`web/src/ui/calm/FullListPage.tsx:209`), `Page`, `PageHead` (`web/src/ui/calm/Page.tsx:72`, `:27`), `ReadState`, `StaleFailure` (`web/src/ui/calm/ReadState.tsx:37`, `:83`), `TimeLabel` (`web/src/ui/calm/TimeLabel.tsx:43`)
- Reused: `Sheet`, `DialogActions`, `DIALOG_BUTTON` (`web/src/ui/responsive/Sheet.tsx:40`, `:83`, `:16`), `PRIMARY`, `FACTS`, `FACT_LABEL`, `FACT_VALUE` (`web/src/ui/screens/task/look.ts:75`, `:62`, `:65`, `:68`), `WORK_ROUTE` (`web/src/core/work/features.ts:56`), `lazyScreen` (`web/src/ui/lazy/screen.tsx:53`), `uuid7` (`web/src/core/encoding/ids.ts:14`)
  - For: ten rows at most with "Show all", the full lists with their search and "Load more", the facts of a rule, the times, the dialogs, the pages' routes behind the feature switch `work_management` (`WORK_ROUTE`; no switch of a rule, which follows #2277), the pages as lazy chunks, the ID of a new rule chosen once
- Added: `RULE_KIND`, `RULE_NAME_MAX`, `RULE_DESCRIPTION_MAX`, `RULES_LIVE_MAX`, `PAGE_MAX`, `RULE_FIGURE_MAX`, `RUNS_SHOWN`, `RUNS_TOTAL_MAX`, `RUNS_TOTAL_BOUND`, `TRIGGERS`, `OUTCOMES`, `RULE_STATES`, `CATEGORIES`, `SET_FIELDS`, `NOTIFY_WORDS` (`web/src/core/work/automation.ts:21`, `:24`, `:25`, `:29`, `:30`, `:34`, `:38`, `:43`, `:44`, `:46`, `:57`, `:70`, `:74`, `:76`, `:89`)
- Reused: `ActionGroup` (`web/src/ui/calm/ActionGroup.tsx:113`), with an opt-in added for it: `flipStart`, `opensStart` (`web/src/ui/calm/ActionGroup.tsx:41`, `:100`)
  - For: a rule's actions, the name in its menu and the archive in its destructive group (C13), the menu inside a phone's viewport
- Added: `Trigger`, `Condition`, `Action`, `RuleSpec`, `Rule`, `Run`, `Template`, `Paged`, `RuleFigures`, `FullReason`, `FULL_REASONS` (`web/src/core/work/automation.ts:91`, `:98`, `:104`, `:114`, `:123`, `:139`, `:151`, `:157`, `:165`, `:174`, `:175`)
- Added: `RunsPage`, `RulesPage`, `parseRule`, `parseRun`, `parseRules`, `parseRuns`, `parseTemplates` (`web/src/core/work/automation.ts:180`, `:187`, `:261`, `:290`, `:322`, `:352`, `:360`)
- Added: `RulesQuery`, `readRulesPage`, `readRule`, `readTemplates`, `readRuns`, `Creation`, `holdsSpec`, `recheckRule`, `AccessLost`, `guardedClient`, `createRule`, `archiveRule` (`web/src/core/work/automation.ts:389`, `:396`, `:410`, `:417`, `:423`, `:441`, `:456`, `:471`, `:483`, `:492`, `:511`, `:530`)
  - For: the rules, the catalog's ready rules and the runs with the hub's total read and checked against their contracts, a new rule stored under the client's ID only when none is stored under it and recovered only as submitted, a stored rule checked again before its name is sent again, archived; no stored rule written whole
- Added: `RuleProfile`, `ruleProfile`, `ruleProfiles`, `checkedRuleName`, `checkedDescription`, `readRuleNames`, `writeRuleProfile`, `oneRowPerRule`, `RULES_INCONSISTENT`, `figuresDiffer`, `shownOrder` (`web/src/core/work/automation.ts:538`, `:551`, `:562`, `:570`, `:576`, `:582`, `:589`, `:617`, `:628`, `:632`, `:639`)
  - For: the name and description of a rule as the reader sees them, counted in code points as the contract counts them; one row per rule of a full list, and a full list whose reads still differ said as such
- Added: `ValueName`, `conditionText` (`web/src/core/work/rule-text.ts:29`, `:75`)
  - For: a rule's condition shown as text of the query language, an ID by its name or in words
- Added: `RulesRead`, `useRulesRead`, `useRuleProfiles`, `useLaterPages`, `useMoreRules`, `useReadableWorkgroups` (`web/src/ui/screens/automation/hooks.ts:47`, `:62`, `:80`, `:101`, `:126`, `:133`)
- Added: `VisitRead`, `useVisitRead`, `visitView`, `RunsRead`, `useRuns`, `PageNames`, `usePageNames` (`web/src/ui/screens/automation/hooks.ts:141`, `:153`, `:197`, `:207`, `:220`, `:258`, `:281`)
  - For: every read guarded per request and started at once, read again at every visit and after every write, the answer read before kept above a failed re-read (never across a workgroup), the later pages of a full list belonging to the first page they follow
- Added: `fieldWord`, `ruleLabel`, `stateWord`, `outcomeWord`, `RuleWords`, `useRuleWords` (`web/src/ui/screens/automation/words.ts:52`, `:57`, `:63`, `:66`, `:86`, `:101`)
- Added: `useHandOnFocus`, `useStillAllowed`, `HandsOnFocus` (`web/src/ui/screens/automation/parts.tsx:74`, `:90`, `:105`)
- Added: `automationPath`, `automationAllPath`, `rulePath`, `runsPath`, `RuleItem`, `ruleItems`, `ruleKey`, `NamesFailure`, `RuleRow`, `templateWords`, `NewRuleDialog`, `ProfileDialog` (`web/src/ui/screens/automation/parts.tsx:37`, `:38`, `:39`, `:40`, `:44`, `:53`, `:66`, `:116`, `:130`, `:222`, `:249`, `:489`)
- Added: `topicAllPath`, `AutomationScreen`, `AutomationAllScreen`, `TopicAutomationScreen`, `TopicAutomationAllScreen` (`web/src/ui/screens/automation/RulesScreen.tsx:58`, `:438`, `:454`, `:469`, `:485`)
- Added: `DESCRIPTION_PREVIEW_CHARS`, `descriptionPreview`, `CONDITION_PREVIEW_CHARS`, `conditionPreview`, `RuleScreen`, `RuleRunsScreen` (`web/src/ui/screens/automation/RuleScreen.tsx:61`, `:68`, `:97`, `:101`, `:580`, `:695`)
- Added: `nav` (`web/src/ui/screens/automation/nav.ts:9`), `routes` (`web/src/ui/screens/automation/routes.tsx:17`), `topicViews` (`web/src/ui/screens/automation/topic-views.ts:7`), the texts of the area automation, from `title` on (`web/src/core/i18n/lazy/automation.en.json:2`, `web/src/core/i18n/lazy/automation.de.json:2`)
- Added: `page.automation` (`web/src/core/i18n/catalog/shell.en.json:59`) and `view.automation` of the area worknav (`web/src/core/i18n/lazy/worknav.en.json:7`)
- Added: the list IDs `work.rules`, `work.rule-runs` (`web/src/core/lists/ids.ts:77`, `:78`)

**Changed by the repair of the runs of a rule** (pull request #2285; places as on its branch).

- Changed: the statement of the runs of a rule, now `rule_runs_sql` (`src/agent_hub/automation/store.py:358`), used by `rule_runs`, ordered by the columns of the index `automation_run_rule`
  - For: the runs of a workgroup whose runs are older than most read as one range of the index (V-PR2285); the route, its answer and its pages are unchanged

**Reused and added by WM-20** (pull request #2541; places as on its branch).

- Reused: the one drag and drop of WM-06 `useDragDrop`, `DragHandle`, `dropZone`, `DROP_OVER`, `MoveMenu`, `PendingMark`, `Refusal` and `Announcer` (`web/src/ui/work/DragDrop.tsx:146`, `:419`, `:404`, `:410`, `:600`, `:742`, `:785`, `:737`) with `isPending` (`web/src/core/work/dnd.ts:81`)
  - For: a card moved to another column or in its column by pointer, touch, keyboard or its menu, the pending mark, the refusal in words and the announcement; no second behaviour
- Reused: the one write of the hub fields `putFields` (`web/src/core/tasks/tickets.ts:302`) and the rank of a task `rankTask` (`web/src/core/work/children.ts:93`)
  - For: a drop on a column (status and rank in one request) and a move in its column (`POST /v1/tasks/rank`)
- Changed: `WorkFields` (`web/src/core/tasks/tickets.ts:186`) gains the write-only `rank`
  - For: the place of a dropped card sent with its status, so the hub decides both at once
- Reused: the shared parts `TaskKey` (`web/src/ui/work/TaskName.tsx:50`), `TicketParts` (`web/src/ui/work/TicketParts.tsx:38`), `taskWords` (`web/src/core/work/label.ts:32`), `selectRowsOf` (`web/src/core/work/children.ts:78`),
  `useOrgView`, `useDirectory`, `useTitle` and `useTitles` (`web/src/ui/screens/tasks/hooks.ts:28`, `:36`, `:44`, `:127`), `personName` (`web/src/ui/names/names.tsx:16`), `useWorkNames` (`web/src/ui/work/hooks.ts:44`), `isCategory` and `isUrgencyCode` (`web/src/core/work/codes.ts:64`, `:69`)
  - For: a card and a row of the full lists (key, title, ticket parts, person), the writer's right, the names of a status and of a lane
- Reused: the query of the task overview `useQuery` (`web/src/ui/screens/tasks/useQuery.ts:39`) and its words of a problem `useProblemText` (`web/src/ui/screens/tasks/QueryBar.tsx:52`)
  - For: the quick filters switched on resolved and split as the query field does it, only the hub part sent, a filter that cannot be applied said in the query field's words
- Changed: the epic of a task read once per sign-in, moved out of `EpicBadge` (`web/src/ui/work/EpicBadge.tsx:20`) into the added `useEpic` with `EpicRead` (`web/src/ui/work/useEpic.ts:28`, `:15`), which `EpicBadge` now uses unchanged in what it shows
  - For: the name of an epic lane and the epic of a card read in one place, from the store first, once per sign-in and epic, a failed read never repeated
- Reused: the calm building blocks `Page` and `PageHead` (`web/src/ui/calm/Page.tsx:72`, `:27`), `ReadState` and `StaleFailure` (`web/src/ui/calm/ReadState.tsx:37`, `:83`), `FullListPage` (`web/src/ui/calm/FullListPage.tsx:209`), `ToggleGroup` (`web/src/ui/responsive/ToggleGroup.tsx:24`), `FailedRead` (`web/src/ui/screens/task/work/TaskOfPage.tsx:24`)
  - For: the board, its failed reads, the column switch on a phone and the two full lists
- Reused: the extension point of a topic's views `topicViews` and `TopicView` (`web/src/ui/work/topicViews.tsx:51`, `:22`) with `useTopicView` (`web/src/ui/screens/topics/context.ts:19`), `WORK_ROUTE` and `workManagementOn` (`web/src/core/work/features.ts:56`, `:33`),
  `lazyScreen` (`web/src/ui/lazy/screen.tsx:53`), `sendErrorCode` (`web/src/core/tasks/send.ts:91`), `formatDuration` (`web/src/core/work/worklogs.ts:378`)
  - For: the view `board` in the topic's navigation, the sub-pages behind the switch, the pages as lazy chunks, a failure by its code, the remaining time of a board
- Changed: `ViewSwitch` (`web/src/ui/screens/tasks/OverviewScreen.tsx:1040`) names the overview's third mode "Situation board" while the switch is on (`mode.situation`, `web/src/core/i18n/lazy/ticketing.en.json:195`, `web/src/core/i18n/lazy/ticketing.de.json:195`); its mode and code stay `board`
- Added: the board's reads and writes `boardOf`, `boardsOf`, `boardViewOf`, `cardsOf`, `lanesOf`, `boardsPath`, `viewPath`, `cardsPath`, `lanesPath`, `loadBoards`, `loadBoardView`, `loadColumnCards`, `loadLanes` (`web/src/core/work/board.ts:103`, `:131`, `:214`, `:259`, `:273`, `:309`, `:311`, `:314`, `:317`, `:336`, `:343`, `:367`, `:387`)
- Added: the sealed names and quick filters `BOARD_KIND`, `parseBoardProfile`, `selectBoardProfiles`, `readBoardProfiles`, `columnName`, `shownFilters`, `quickFilterText`, and a drop's fields `rankTarget`, `isRankTarget`, `rankOf`, `dropFields`, `dropOnColumn` (`web/src/core/work/board.ts:38`, `:420`, `:458`, `:467`, `:472`, `:482`, `:489`, `:499`, `:500`, `:501`, `:512`, `:524`)
- Added: the board `BoardScreen`, `useBoardRead`, `QuickFilters`, `Lanes`, `LaneSection`, `ColumnGrid` and `Card` (`web/src/ui/screens/board/BoardScreen.tsx:150`, `:108`, `:326`, `:448`, `:522`, `:601`, `:840`),
  the face of a card's "Move to …" `MOVE_FACE` (`:800`), its full lists `BoardColumnScreen` and `BoardLanesScreen` (`web/src/ui/screens/board/BoardColumnScreen.tsx:95`, `web/src/ui/screens/board/BoardLanesScreen.tsx:66`)
- Added: the parts of the three pages `useTopicBoards`, `chosenBoard`, `useBoardProfile`, `useBoardName`, `useColumnName`, `LaneName`, `laneCount`, `useQuickFilters`, `noticed`, `FilterNotice`, `filterQuery`, `boardSearch` (`web/src/ui/screens/board/parts.tsx:47`, `:123`, `:132`, `:157`, `:173`, `:181`, `:223`, `:241`, `:279`, `:283`, `:308`, `:315`)
- Added: the discovery files `routes` and `topicViews` (`web/src/ui/screens/board/routes.tsx:15`, `web/src/ui/screens/board/topic-views.ts:7`), the lazy text area `board` (`web/src/core/i18n/lazy/board.ts`, `web/src/core/i18n/lazy/board.en.json:2`, `web/src/core/i18n/lazy/board.de.json:2`) and `view.board` of the area worknav (`web/src/core/i18n/lazy/worknav.en.json:4`)
- Added: the list IDs `topic.board.cards`, `topic.board.lanes` (`web/src/core/lists/ids.ts:63`, `:64`)
- Added: the data of the tests `seedBoard` (`web/e2e/helpers/work.ts:254`) and the spec `web/e2e/board.spec.ts`

**Reused and added by WM-15b** (pull request #2577; places as after its follow-up #2628).

- Reused: `DETAIL_SECTIONS` (`web/src/ui/screens/task/work/DetailColumn.tsx:145`, the entry `automation` added after the dates), `DetailItem`, `useSaid`, `useTaskWords` (`web/src/ui/screens/task/work/parts.tsx:60`, `:26`, `:17`)
  - For: the section in the detail column as the watchers and the time stand there, its announcements and the task's words in the full list's heading
- Reused: `TaskOfPage`, `FailedRead` (`web/src/ui/screens/task/work/TaskOfPage.tsx:66`, `:24`), `FullListPage` (`web/src/ui/calm/FullListPage.tsx:209`), `TimeLabel` (`web/src/ui/calm/TimeLabel.tsx:43`), `LiveRegion` (`web/src/ui/a11y/LiveRegion.tsx:14`), `useFocusAfter` (`web/src/ui/a11y/focusAfter.ts:9`), `RefusalBox`, `PendingMark` (`web/src/ui/work/DragDrop.tsx:827`, `:742`)
  - For: the full list with its search and "Load more", a failed read said with "Try again", the times, a refusal in words, the mark of an answer on its way and the focus kept off the body
- Reused: `startAgent`, `startPrompt`, `selectMeta` (`web/src/core/tasks/tickets.ts:460`, `:153`, `:109`), `taskAction` (`web/src/core/tasks/details.ts:15`), `PROMPT_MAX`, `sendErrorCode` (`web/src/core/tasks/send.ts:74`, `:91`)
  - For: "Start an agent" as the task page's "Start agent" starts one, with the same prompt preset, offered only where the hub offers `start_agent`
- Reused: `readRuleNames`, `ruleProfile`, `parseRun` (`web/src/core/work/automation.ts:582`, `:551`, `:290`), `ruleLabel`, `outcomeWord` (`web/src/ui/screens/automation/words.ts:57`, `:66`), `useOrgView` (`web/src/ui/screens/tasks/hooks.ts:28`), `personName` (`web/src/ui/names/names.tsx:16`), `WORK_ROUTE` (`web/src/core/work/features.ts:56`), `lazyScreen` (`web/src/ui/lazy/screen.tsx:53`)
  - For: a rule by its sealed name and a run's outcome in the words of the rule pages, the person of an offer by name, the new route behind the feature switch `work_management` as a lazy chunk
- Changed: `parsePage` (`web/src/core/work/automation.ts:307`), now exported, unchanged otherwise
  - For: the pages of a task's runs and offers checked as the pages of a rule's runs are
- Added: `OFFER_STATES`, `OfferState`, `OfferAnswer`, `TASK_RUNS_SHOWN`, `TASK_RUNS_PAGE`, `Offer`, `parseOffer`, `parseOffers`, `parseTaskRuns` (`web/src/core/work/task-automation.ts:25`, `:26`, `:29`, `:32`, `:35`, `:38`, `:63`, `:82`, `:87`)
- Added: `readTaskRuns`, `readNewestOffer`, `answerOffer`, `OfferRefusal`, `offerRefusal`, `mayAnswer`, `ruleOfDetail` (`web/src/core/work/task-automation.ts:96`, `:110`, `:118`, `:134`, `:136`, `:146`, `:153`)
  - For: the runs and the newest offer of a task read and checked against their contracts, an answer counted only as the hub confirms it, a refusal in words, who answers an offer, and the rule of a change of the history
- Added: `TaskAutomation`, `AutomationRead`, `rulePagePath`, `taskRunsPath`, `useTaskAutomation`, `useRuleNames`, `AutomationSection`, `RunLine` (`web/src/ui/screens/task/work/AutomationField.tsx:87`, `:93`, `:100`, `:104`, `:117`, `:177`, `:197`, `:319`)
- Added: `RuleRunsScreen` (`web/src/ui/screens/task/work/RuleRunsScreen.tsx:136`) and its route (`web/src/ui/screens/task/routes.tsx:26`)
- Changed: `HistoryEntry` with `rule` (`web/src/core/tasks/history.ts:123`), set from the audit row (`:165`), and the history's actor (`web/src/ui/task-tabs/history/HistoryTab.tsx:84`, `:185`)
  - For: the rule named as the one who made a change while the switch is on, the platform as before while it is off
- Added: the texts of the task's automation, from `task.label` to `task.names.failed` (`web/src/core/i18n/lazy/automation.en.json:188`, `web/src/core/i18n/lazy/automation.de.json:188`), and `history.rule`, `history.rule.unnamed` of the area ticketing (`web/src/core/i18n/lazy/ticketing.en.json:33`, `web/src/core/i18n/lazy/ticketing.de.json:33`)
- Added: the list ID `task.rule-runs` (`web/src/core/lists/ids.ts:80`) and the view `/o/:org/t/:task/rule-runs` (`web/src/core/monitoring/views.ts:139`)

**Reused and added by the follow-up of WM-15b** (pull request #2628, the findings of the reviews of #2577).

- Reused: `answerInDoubt`, `loadTask` (`web/src/core/tasks/send.ts:107`, `:589`)
  - For: a start whose answer was lost judged as the capture form judges a lost `POST /v1/tasks`, and the task read again before a start and after a start in doubt
- Reused: `useFreshReload` (`web/src/ui/hooks/useFreshReload.ts`), `GLANCE_REFRESH_MS` (`web/src/ui/screens/task/glance/useGlance.ts:22`)
  - For: the section read again after every reconnect or resync of the live channel, when the page is visible again, every minute while visible (the glance's hook and interval) and, with `focus`, which the glance does not pass, when the window gets the focus again
- Reused: the single flight of the tab "History" (`web/src/ui/task-tabs/history/HistoryTab.tsx:129`)
  - For: one read of the section at a time, and one more for what changed meanwhile
- Changed: `startAgent` with `onPosting`, awaited right before the request, whose throw sends nothing (`web/src/core/tasks/tickets.ts:460`, `:470`)
  - For: the check right before the prompt goes, after the device step, and the moment the prompt goes out, so a failure before it is a failure and one after it a start in doubt
- Added: `automationSignal`, `agentStartedAfter` (`web/src/core/work/task-automation.ts:165`, `:184`)
  - For: the newest notification of the reader about the task's automation as a reason to read the section, and an agent started after the offer from the hub's facts
- Changed: `useTaskAutomation` (`web/src/ui/screens/task/work/AutomationField.tsx:117`, the signal `:120`, the single flight `:129`, the reads on return, focus and reconnect `:163`) and `OfferPart` (`:342`: the answered offer `:374`, the form closed `:387`, the refusal with the offer now `:401`, the check `:456`, the start checked twice `:467`, "Answer as taken" `:570`)
- Added: `OfferChanged`, `CheckFailed` (`web/src/ui/screens/task/work/AutomationField.tsx:74`, `:77`)
  - For: a check before the start that found the offer or the task changed, or could not be read, ends it with nothing sent
- Added: the texts `task.offer.answer-taken`, `task.offer.started-after`, `task.offer.changed`, `task.offer.check-failed`, `task.offer.start-doubt`, `task.refused.answered-now` (`web/src/core/i18n/lazy/automation.en.json:214`, `:215`, `:216`, `:217`, `:218`, `:220`, `web/src/core/i18n/lazy/automation.de.json:214`)

### Reused and added by WM-21

The backlog and the sprints (section 4, "Built by WM-21"; 06-web.md §12.1j) reuse what exists and add only their pages, their reads and writes and their texts:

- Reused: the one drag and drop of WM-06 `useDragDrop`, `DragHandle`, `dropZone`, `DROP_OVER`, `MoveMenu`, `PendingMark`, `Refusal`, `refusalText` and `Announcer` (`web/src/ui/work/DragDrop.tsx`) with `isPending` and `refusalOf` (`web/src/core/work/dnd.ts`)
  - For: a task planned into a sprint or the backlog by pointer, touch, keyboard or its menu, or moved in its part, with the pending mark, the refusal in words and the announcement; no second behaviour
- Changed: `MoveMenu` gains `align` (`web/src/ui/work/DragDrop.tsx:628`), `start` by default as before, `end` for a button at the right end of a line, so its menu opens towards the page as `ActionGroup` and the account menu do
  - For: the menu of a task of the backlog on a phone, which opened past the screen's right edge
- Reused: the one write of the hub fields `putFields` (`web/src/core/tasks/tickets.ts:302`), the rank of a task `rankTask` (`web/src/core/work/children.ts`) and a drop's place `rankTarget`, `isRankTarget`, `rankOf` (`web/src/core/work/board.ts`)
  - For: a task planned (`sprint_id`), its points, and its move in its part (`POST /v1/tasks/rank`)
- Changed: `WorkFields` (`web/src/core/tasks/tickets.ts:188`, `:189`) gains `sprint_id` and `points`, and `captureFields` (`web/src/core/work/capture.ts:78`, `:82`) takes the plan of "Create"
  - For: a sprint and the points sent with the fields of a task, as the hub takes them (D-906-4)
- Reused: the board's reads and parts `loadBoards`, `loadBoardView`, `loadColumnCards`, `loadLanes` (`web/src/core/work/board.ts:336`, `:343`, `:367`, `:387`), `useTopicBoards`, `chosenBoard`, `useBoardProfile`, `useBoardName`, `boardSearch` (`web/src/ui/screens/board/parts.tsx:315`), the sealed events `changeOrgEvent`, `readKindToStart` and `newestByRef` as `board.profile` uses them
  - For: the boards of the backlog, the sprint of the board sent with its reads, the sealed `sprint.profile` read and written like `board.profile`
- Changed: the board's choice `BoardChoice` moved from the board into its parts (`web/src/ui/screens/board/parts.tsx:72`), unchanged in what it shows; `boardSearch` keeps `sprint`; `scrumBoard` added (`web/src/core/work/board.ts:93`); `BoardView` gains the hub's sprint health (`web/src/core/work/board.ts:175`)
  - For: one choice of a board on the board and on the backlog; one test of a stored Scrum board
- Reused: the parts of the task page `useFieldWrite`, `refusedText`, `DetailItem`, `LiveRegion` and its sections list (`web/src/ui/screens/task/work/DetailColumn.tsx:127`, the entry `sprint` at `:143`)
  - For: the sprint and the points of a task as one more section after its dates, written, pending and refused as the other fields
- Reused: the calm building blocks `Page`, `PageHead`, `ReadState`, `StaleFailure`, `FullListPage`, `Sheet`, `DialogActions`, `DIALOG_BUTTON`, `PRIMARY`, `INPUT`, `useReason`, `TaskKey`, `TicketParts`, `taskWords`, `personName`, `useOrgView`, `useDirectory`, `useTitle`, `useTitles`, `uuid7`, `sendErrorCode`, `lazyScreen`, `WORK_ROUTE` and the extension point of a topic's views `topicViews`
  - For: the backlog, its dialogs, its full lists, a task's row, the view `backlog` in the topic's navigation and the sub-pages behind the switch
- Added: the sprint and its health `SPRINT_STATES`, `Sprint`, `sprintOf`, `Split`, `SprintHealth`, `healthOf` (`web/src/core/work/sprint-forms.ts:7`, `:21`, `:32`, `:51`, `:66`, `:76`)
- Added: the backlog's reads `isSprintId`, `backlogOf`, `backlogPageOf`, `sprintsOf`, `backlogPath`, `backlogTasksPath`, `sprintsPath`, `sprintPath`, `loadBacklog`, `loadBacklogTasks`, `loadOpenSprints`, `loadSprint` (`web/src/core/work/sprints.ts:64`, `:93`, `:129`, `:147`, `:164`, `:175`, `:184`, `:188`, `:199`, `:225`, `:248`, `:322`)
- Added: its writes `createSprint`, `startSprint`, `completeSprint`, `archiveSprint`, `followsParent`, `sprintRefusal`, `planTask` and a task's plan `pointsOf`, `sprintOfRow`, `typedPoints` (`web/src/core/work/sprints.ts:271`, `:276`, `:292`, `:309`, `:328`, `:340`, `:358`, `:365`, `:373`, `:380`)
  - For: `followsParent` with `levelOf` (`web/src/core/work/parents.ts:36`) and `selectOwnType` (`web/src/core/work/types.ts:52`) tells a sub-task that follows its parent from a sprint that no longer takes tasks, which the hub answers alike
- Added: the sealed names `SprintProfile`, `sprintProfile`, `checkedSprintName`, `checkedGoal`, `readSprintNames`, `writeSprintProfile` and the days `sprintDaysProblem` (`web/src/core/work/sprints.ts:391`, `:403`, `:415`, `:421`, `:427`, `:433`, `:445`)
- Added: the backlog `BacklogScreen`, `BacklogBody`, `Planning`, `FurtherChoice`, `SprintPart`, `Part`, `Item`, `CreateDialog`, `StartDialog`, `CompleteDialog`, `ArchiveDialog` (`web/src/ui/screens/backlog/BacklogScreen.tsx:165`, `:223`, `:342`, `:561`, `:597`, `:702`, `:809`, `:1037`, `:1131`, `:1212`, `:1286`)
- Added: the bounds of the backlog `SPRINTS_LEAD`, `SPRINT_TASKS_SHOWN` (`web/src/ui/screens/backlog/BacklogScreen.tsx:101`, `:104`), the page's sentence why "Start sprint" is off while a sprint is active `START_ACTIVE` (`:108`) and the full list of a part `BacklogPartScreen` (`web/src/ui/screens/backlog/BacklogPartScreen.tsx:86`)
- Added: the parts `useSprintNames`, `useOpenSprints`, `usePlanner`, `unitFigure`, `taskCount`, `SprintHealthPanel`, `SprintChoice`, `backlogPath` (`web/src/ui/screens/backlog/parts.tsx:30`, `:73`, `:108`, `:114`, `:125`, `:131`, `:199`, `:241`)
- Added: the data of the tests `seedBacklog` with its fullest state and of the volume gate `seedFullestBacklog` (`web/e2e/helpers/work.ts:343`, `:418`)
- Added: the section of the task page `SprintSection` with `useSprintChoices` (`web/src/ui/screens/task/work/SprintField.tsx:108`, `:69`) and the plan of "Create" `CapturePlan`, `capturePoints`, `captureSprint` (`web/src/ui/screens/tasks/CaptureWork.tsx:308`, `:300`, `:303`)
- Added: the discovery files `routes` and `topicViews` (`web/src/ui/screens/backlog/routes.tsx:14`, `web/src/ui/screens/backlog/topic-views.ts:7`), the lazy text area `backlog` (`web/src/core/i18n/lazy/backlog.ts`, `backlog.en.json`, `backlog.de.json`) and `view.backlog` of the area worknav (`web/src/core/i18n/lazy/worknav.en.json:5`)
- Added: the list IDs `topic.backlog.sprint`, `topic.backlog.tasks` (`web/src/core/lists/ids.ts:67`, `:68`) and the volume spec `web/e2e/volume/backlog.spec.ts`
- Added: the lanes of the volume gate's board `LanesSeed`, `seedLanes` (`web/e2e/helpers/work.ts:458`, `:469`)
  - For: `web/e2e/volume/board.spec.ts` measures the full list of the lanes on a stored board with the swimlane urgency, and the full list of a column on `inProgress`, where the data set's tasks stand
- Changed: `RUNS_SHOWN` (`web/src/core/work/automation.ts:38`), now 5, as many as `TASK_RUNS_SHOWN` (`web/src/core/work/task-automation.ts:32`), and the overview of the runs on the page of a rule links its full list above it (`web/src/ui/screens/automation/RuleScreen.tsx:356`)

## 14. Open decisions of the owner

Each has a recommendation; the packages build by it until the owner decides otherwise.

- **D-906-1 – Is a topic shown as a project?**
  The concept says twice that there is no project level ([§2 point
  6](../KONZEPT.md#k-2-b6): "Eine separate Projektebene existiert nicht"; [§12 point 1](../KONZEPT.md#k-12-b1): "Keine
  Projektebene"), and so do the requirements R-2.10 and R-12.2 of `01-requirements.md`, the glossary entry "Task" of
  `00-overview.md` ("No project level exists"), the end-to-end case E2E-08 of `07-testing.md` ("no project object in
  API/UI") and the test title "no project level" of `web/e2e/whiteboard.spec.ts` (line 105).
  The order asks for a left
  sidebar "with the topic (project) and its views". (a) A topic is shown as a project in navigation and wording – the
  data stays a topic and no level between workgroup and task is added.
  The owner's decision is then recorded as a rule
  of part B of the concept that names the two statements under its "Bezug" as replaced; part A keeps its wording (part
  D, no. 4).
  The package that builds the navigation amends R-2.10, R-12.2, the glossary entry, E2E-08 and the title of
  that test, nothing of the concept.
  Or (b) the views hang under "Tasks" by topic, with the word "Thema / Topic" and
  no entry "Projects".
  *Recommendation:* (a), as the order asks.
- **D-906-2 – Who configures?**
  Workflows, types, keys, boards and rules by admins of the organization only, or by
  every member, as topics, fields and labels today.
  *Recommendation:* admins only; planning (sprints, rank, the
  fields of a task) stays with everyone who may write the tasks.
- **D-906-3 – What may a gadget show?**
  The order names gadgets that show rows or a chart whose one place is
  elsewhere; E-61 wants every view in one place. (a) A gadget shows a figure or the beginning of that place and
  links to it, never a second full presentation; or (b) a gadget is only a figure with a link.
  *Recommendation:* (a).
- **D-906-4 – Dark mode for every page of the app** as part of this work, or for the new pages only.
  What has a
  look of its own keeps it either way (section 10).
  *Recommendation:* every page of the app: one look, one switch.
- **D-906-5 – A board column opens with a bounded beginning of its cards** and its full list one step away (C3).
  Is
  that the reading of E-70 the owner wants for a board?
  *Recommendation:* yes; the alternative is an explicit
  exception of the owner for work surfaces, which this design does not assume.
- **D-906-6 – Rule [E-77](../KONZEPT.md#e-77)** was entered from the written order of the task, given in English
  through the owner's agent.
  Does the owner confirm the entry as a rule of the owner?
  *Recommendation:* confirm.
  If
  the owner declines, the entry and its requirement row are removed and this ADR cites E-41 alone.
- **D-906-7 – As whom does a rule act?**
  With the rights of the person who last saved it (an admin under the
  recommendation of D-906-2; section 8), or in every workgroup, as the platform.
  *Recommendation:* that person's
  rights; an organization that wants a rule everywhere has it saved by a person who writes everywhere.
- **D-906-8 – One workgroup per tree** (invariant 3).
  The cost: work of one epic that is done in several workgroups
  needs an epic per workgroup; a topic, a board, a sprint and the timeline still span workgroups.
  The alternative,
  trees across workgroups, needs a view of every tree per reader and recorded exceptions to invariant 2.
  *Recommendation:* one workgroup per tree.
- **D-906-9 – A rule names no task** (invariant 4)**, and no transition condition looks at the tasks that block a
  task** (section 1).
  The cost: no rule "for the children of epic X" – a label or a sprint serves instead – and no
  workflow that holds a task until its blockers are done; the timeline shows a late dependency.
  *Recommendation:* as
  designed; both can be added later without a change of stored data.
- **D-906-10 – The hub's own close paths** – the close of a task, a task booked as done by its agent or by the system
  when its pull requests ended (ADR-107, [ADR-387](387-tasks-the-system-books-as-completed.md)) – in a topic with an
  own workflow: (a) they complete the task without the workflow's conditions, as today, or (b) they are refused while
  a condition fails.
  *Recommendation:* (a): these paths follow facts that have happened, and with (b) an agent could
  no longer book its task as done.
- **D-906-11 – What a client forms itself over sealed values.**
  The owner rule "The frontend shows what the database
  holds" asks that a case which only a change of what is stored sealed could fix is named for the owner.
  There are
  five, in each of which a value is sealed, so the hub can neither filter, sort, group nor count by it: (1) the
  bounded scan with its count of searched tasks, for the part of a query the client evaluates – inside the part of a
  query the client evaluates, the client makes every day-dependent comparison, a function of the reader's day and a
  time value compared with a day alike, for the same time zone it sends to the hub (invariant 15) –, a title search
  and a picker over titles – as the task overview does today; (2) a sort or a search by a sealed value – a title, a
  label, a custom field, the sealed name of an object; (3) a pie gadget grouped by a sealed field; (4) the count of a
  table group by a label or a custom field, and of every group while a filter over a sealed value is active (ADR-455
  §5a); (5) lists that exist only as sealed objects – dashboards and saved filters –, which the client orders and
  counts, the "removed" mark being inside the sealed body.
  Everything else is a hub answer (invariant 7); the range
  filters over the number, the creation and the last activity, which both clients evaluate on the base, are no such
  case, because the hub holds those values, and become the hub's (Context). (a) Keep the five; (b) show no client
  number and offer no client sort; (c) store the values in plaintext.
  *Recommendation:* (a): each number says how far
  the client searched or how many sealed objects it opened and never stands for a figure of the hub; the base has the
  first, second and fourth today, and (c) weakens the encryption design, which the rule itself excludes.
- **D-906-12 – When the `assignee=me` default of the addendum of ADR-107 (its point 3) is built, does it apply to a
  request that carries a query?**
  The addendum (decisions of the owner of 2026-12-02) gives a list or count request
  of an agent or a session that names no `assignee` the hub's default `me`; that default is not built on the base
  (section 6).
  Its words, of the filter `assignee`: "When it is absent, the hub applies the default of the caller's
  kind: **an agent** (the CLI, the hosted orchestrator, the MCP server; a principal of kind `agent`) and a
  **session** (point 5): `me`, the acting person of point 1.
  This keeps orchestrators off the work of others. **a
  browser session** (the web app): the person's stored view (point 8), `all` while there is none."
  A query can state its own assignee clause, and every client sends the same
  query (the agent tool today, the web client with WM-11). (a) A request that carries a query gets no default: the same query selects the same rows in every client,
  and an agent's list default does not apply to its queries - an agent that wants only its person's tasks writes
  `assignee = currentUser()`. (b) The default applies to a query request as to every other: an agent keeps off the
  work of others also in its queries, and the same query then selects other rows in the agent tool than in the web
  client, whose default is the person's stored view.
  *Recommendation:* (a), because a query states its own assignee
  clause and the same query must select the same rows in every client.
  Until the owner decides, nothing is built
  either way.
- **D-906-13 – How many tasks does a sprint hold?** (added by WM-07)
  Section 4 names a capacity bound of a sprint without a number.
  Completing or archiving a sprint, and archiving a board or changing it to Kanban, move every open task in one
  request, each with its row update and the task's six history triggers, audit row and frame (about 0.5 ms per task
  at a volume like production's), and a parent planned into a sprint moves its sub-tasks the same way; rule E-87
  bounds every call to 100 ms.
  (a) 50 tasks per sprint, and a board's change refused while its planned sprints hold more than 50 together
  (`sprint_tasks`), so every act moves at most 50 tasks in one request.
  At 100 (WM-07's first value) the median stayed near 60 ms, but a parent with 99 sub-tasks and a board's change to
  Kanban had requests over 100 ms (3 and 1 of 1,000, hub-call-inventory M27), so 100 does not hold the rule.
  (b) A higher capacity with the completion and the moves as jobs: the act closes the sprint and a job moves its tasks
  in batches, so the sprint's open tasks stand in a closed sprint until the job ran, a board's change waits for it,
  and a parent's sub-tasks follow it later.
  *Recommendation:* (a), built by WM-07: a sprint of 50 tasks, sub-tasks counted, fits the sprints teams plan for one
  or two weeks, and (b) adds a state between closed and settled that every reader of a sprint would have to know; (b)
  stays the way to more when teams need it.

## Consequences

- A person who knows Jira finds projects or topics, boards, a backlog, sprints, a timeline, reports, dashboards,
  filters and automation at the places and under the names they expect; an agent reaches each with the agent tool.
- The hub learns the structure of the work – which status, type, parent, sprint, rank, dates, points and time a task
  has, who watches it, and the rules in codes – and no name or text.
  The package that adds a datum adds its row to
  the list of what the hub sees (04-crypto.md §7).
- This ADR fixes decisions, not contracts.
  A reader who needs a route, a field or a bound finds it in the
  specification sections the owning package wrote and in that package's amendment of its section here; until a
  package is merged, the built state of the specification holds and says nothing of its function.
- The detailed draft from which this design was reduced stays on the branch `docs/work-management-design-detail` as
  working material for the packages; it is not part of the repository's documents and binds nobody.
- Rollout: every package merges with the switch off in staging and production; DEV runs everything switched on, and
  the other environments follow by a change of the switch file.

## Deviation from DESIGN.md

None beyond ADR-001.
