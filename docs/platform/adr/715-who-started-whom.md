# ADR-715: Who started whom – the start tree of the sessions in one read

Status: Proposed (2026-12-07)

- [KONZEPT](../KONZEPT.md): [E-50](../KONZEPT.md#e-50), [E-61](../KONZEPT.md#e-61)
- Deviates from DESIGN.md: no
- Summary: A page "Who started whom" (`/o/:org/starts`, category Tasks, linked from every task's tab "Sessions", which is the tree of that one task) shows a tree from the creator of each task over the task's main session down to every subagent, each with its model, start time and how many it started, and a header with the time of the data and the sessions per model.
  The hub delivers the whole tree in one read (`GET /v1/orgs/{org}/session-starts`, structure only, only what the caller may read); the page shows that read as it is and reads it again when the live channel brings something the read does not show.
  A person may pin a task: the hub lists pinned tasks first, the newest pin first (a repeated pin keeps its time), so a pinned task stands first among its creator's tasks (since the addendum of 2026-12-23 first in its group, or in the card's one list while the card is ungrouped).
  The card at the top that holds it comes first - its creator's card, or, for a creator inside another task's tree, that tree; the pin is stored on the hub (`hub.task_pin`, `PUT`/`DELETE /v1/tasks/{task}/pin`).
  The agent tool has `session starts`, `task pin` and `task unpin`.

(Numbered after its pull request, `adr/README.md`.)

![The page with test data: an orchestrator, the pinned task first, subagents on three levels](715-who-started-whom.png)

## Context

Which session started which one could only be put together from one `session show` per session: minutes of calls
that ran into the hub's rate limit.
The existing views each answer another question: the task's tab "Sessions" (06-web.md
§5.3) lists the sessions of one task with their state, device and usage; the agent tree of the situation view (§4.0) is
loaded per task (`GET /v1/tasks/{task}`, at most 100 sessions) to show who works on an entry now; the monitoring (§9.1)
shows where sessions run (devices, VMs).
None of them shows the start relation across tasks, nor who created a task.

## Decision

1. **One read.**
   `GET /v1/orgs/{org}/session-starts` (`org:member`) answers the tasks of the workgroups the caller reads
   (the rule of the situation view, `readable_workgroups`) that have a session – open, closed within the situation
   view's `DONE_WINDOW` (24 hours), or pinned by the caller – pinned first, then the newest activity (the list rule), at
   most 200 (`more` counts the rest, up to 1,001, which means that many or more; #2892), and their sessions oldest first with ID, task, parent, model and start time only,
   at most 5000, taken task by task in the list's order so that a cut (`sessions_cut`) drops the last tasks' sessions.
   With `task` it answers that one task whatever its age (the agent tool's view of one task).
   The answer carries no
   title, prompt or output.
2. **The creator** of a task a session captured with `person.request` (`task.request_operation_id`) is that session,
   for the person it acted for (the task's owner): its `task.meta` is the device's. Every other task's creator is the
   author of its first `task.meta` written by a person or an agent (the hub's receipt order, `scope_seq`,
   `author_kind` `user` or `agent`; a device's is skipped, as for the task's owner in the clients); for an agent that is
   a main orchestrator bound to a session (`hub.agent.session_id`) the creator names that session.
   A creator's session
   is named only when the caller reads its workgroup.
   A session the caller cannot read never appears: not as a node,
   not by its ID or model, not in a count (a parent's count is the number of nodes shown below it).
   The creators are
   looked up for the listed tasks only, after the limit.
3. **The tree in the client.**
   An orchestrator session that is itself a node of the tree takes the tasks it created
   below it; otherwise the creator is a node at the top.
   In a cycle of creators (tasks that created each other) each orchestrator whose own task no top node reaches heads a
   node at the top with its own tasks directly below it, so every session is a node once.
   The top nodes follow the best placed task each holds, so a
   pinned task comes first also below an orchestrator.
   A task's main session is labelled with the task's title.
   Every session shows its model in words, its start time (the exact time behind the label's button, by keyboard and
   touch) and, in a read the hub did not cut, how many it started; the page shows no ID, not even in a tooltip: a
   subagent's row, and a creator's session at the top while its task is listed, link to the session page, which shows
   it; a creator's session without that link (the read does not say its organization) and a person or agent without a
   known name keep their ID behind a copy control (`NameWithId`); the agent tool prints the short ID.
4. **Live.**
   The page shows the read as it is and merges no frame into it (owner rule 2026-12-10).
   It reads the tree again by one rule, for the first read and every later one: each attempt takes a snapshot of what
   the browser holds as it is sent (the sessions with their models, the version of each attention record including its
   state); the page reads again for what the browser holds now that was not in the snapshot in that form and that the
   shown tree does not show (a session, also of a task created since, a changed model, a record of a listed task), and
   once after a failed attempt (a second failure in a row ends the retries until a new change, a new connection round
   or "Reload").
   It reads at most once per window of the monitoring overview after the last attempt (`RELOAD_MS`, 15 seconds, the
   same schedule the overview uses for entities it does not list yet) – one request, never one per frame – and on
   every new connection round of the live channel (missed frames are not replayed); starting any read cancels the
   timer, which only the attempt that ended last sets again.
   What the person may no longer read is not shown: the page starts anew for another organization; a read or the live
   channel of the organization ended by a final refusal (the channel's `FATAL_CODES` but `session_expired`, after which
   the person signs in again on the page) drops the tree.
   The page watches two sets of workgroups in the verified organization state, kept apart: those the person reads
   (the hub lists tasks only by this access) and those released to support (through which the hub may name a creator's
   session); a workgroup lost from either set drops the tree and reads again, also one that stays in the other set (a
   member who loses a workgroup that is released at that moment), and one gained in either set reads again and keeps
   the tree; an answer still on its way then writes nothing, not even its task rows into the shared store.
   Once, against the first verified organization state, the tree on the page and an answer sent before that state
   are checked: a listed task of a workgroup the person does not read (a release does not count here) drops the tree
   and reads again; a later answer is not checked, as the hub may know a newer grant than the browser.
   Any other failure keeps the last tree.
5. **Pin.**
   `PUT`/`DELETE /v1/tasks/{task}/pin` (`task:read`) store the person's pin in `hub.task_pin` (hub migration
   `0096_task_pins`; audit `task.pin`/`task.unpin`), so the order is the same in every browser and in the agent tool
   (rule E-50); a pin is personal and changes nothing for others.
   No pin is deleted (a choice of this design, not a demand of E-66): an unpin sets the
   pin's `unpinned_at` and keeps the row, a later pin adds a new row, and only open pins count; the table has no
   foreign key, so no deletion elsewhere deletes a pin.
6. **One place** (E-61).
   The tree of one task is its tab "Sessions", which gains the start time and how many each
   session started; the page is the same view at the scope of the organization (ADR-642 §1: the same view of another
   scope at the place of that scope), and the tab links to it.
7. **Agent tool.**
   `session starts --org [--task]`, `task pin --task`, `task unpin --task` (agent-parity.md).

## Consequences

- One more table of plaintext metadata (user, task, organization, time; 04-crypto.md §7).
- The read is bounded (200 tasks, 5000 sessions) and served by the indexes of the task list and `session (task_id)`; the
  volume test reads 200 tasks with 1 400 sessions in one request.

## Addendum (2026-12-23): the tasks of a creator in groups by state

A change of the view approved in the design prototype on 2026-12-23, with additions to the read.
Below a creator at the top its tasks stand in up to four groups, "Waiting", "Running", "No agent" and "Finished", each a row of the same windowed list (06-web.md §5.3a).
Every task row of `GET /v1/orgs/{org}/session-starts` carries its attention record as the rows of a task list do (the same serializer, one read for the answer, only listed tasks), and every task its `group`, which the hub derives from the record's `work_state`.
The answer's `creators` are the figures of each creator's card, counted by the hub: its distinct tasks, never its main sessions (a continuation adds a main session to the same task), and its tasks per group; a cut read carries none (rule E-58).
The page groups, rings and counts from this answer alone (owner rule 2026-12-10: the browser counts nothing) and never from a record another page left in the browser's store; an attention record of a listed task the read does not show and a new connection round of the live channel read the tree again (decision 4).
While a task of a creator has no group, that creator's tasks stay ungrouped; an older hub sends no group and no figures, and the page then shows none.
Open at first are the person's own card (without one, the first card) and, in a card, "Waiting" and "Running" (with neither, its first group); what the person opens or closes holds over a new read.
An open card's head names how many tasks the creator started and its groups carry their counts; a closed card's head also names how many wait and run.
The agent tool prints the same figures on the creator nodes of `session starts`.
