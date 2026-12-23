# ADR-715: Who started whom – the start tree of the sessions in one read

Status: Proposed (2026-12-07)

- [KONZEPT](../KONZEPT.md): [E-50](../KONZEPT.md#e-50), [E-61](../KONZEPT.md#e-61)
- Deviates from DESIGN.md: no
- Summary: A page "Who started whom" (`/o/:org/starts`, category Tasks, linked from every task's tab "Sessions", which is the tree of that one task) shows a tree from the creator of each task over the task's main session down to every subagent, each with short ID, model, start time and how many it started, and a header with the time of the data and the sessions per model.
  The hub delivers the whole tree in one read (`GET /v1/orgs/{org}/session-starts`, structure only, only what the caller may read); the live channel's session frames keep it current.
  A person may pin a task to the top; the pin is stored on the hub (`hub.task_pin`, `PUT`/`DELETE /v1/tasks/{task}/pin`).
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
   most 200 (`more` counts the rest), and their sessions oldest first with ID, task, parent, model and start time only,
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
   The top nodes follow the best placed task each holds, so a
   pinned task comes first also below an orchestrator.
   A task's main session is labelled with the task's title.
   Every session shows its short ID, its model (colour and name), its start time and how many it started.
4. **Live.**
   The page keeps the read and adds the sessions of the `session` frames of the listed tasks (the `tasks`
   slice), also a changed model of a session it has; a session of a task the read did not list that arrives after
   the read was sent (what the browser held then, not a time, decides) reads the tree again at most once
   per window of the monitoring overview after the last read (`RELOAD_MS`, 15 seconds, the same schedule the overview
   uses for entities it does not list yet), also after a failed read – one request, never one per session.
5. **Pin.**
   `PUT`/`DELETE /v1/tasks/{task}/pin` (`task:read`) store the person's pin in `hub.task_pin` (hub migration
   `0096_task_pins`; audit `task.pin`/`task.unpin`), so the order is the same in every browser and in the agent tool
   (rule E-50); a pin is personal and changes nothing for others.
   The hub does not delete (E-66): an unpin sets the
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

A change of the view approved in the design prototype on 2026-12-23, with one addition to the read.
Below a creator at the top its tasks stand in up to four groups, "Waiting", "Running", "Not started" and "Finished", each a row of the same windowed list (06-web.md §5.3a).
The group of a task follows the state its row shows as ring and word (`work_state` of its attention record), so the two never contradict each other.
So that a direct visit groups correctly, every task row of `GET /v1/orgs/{org}/session-starts` carries its attention record as the rows of a task list do (the same serializer, one read for the answer, only listed tasks); an older hub leaves it out.
While a task of a creator has no known state, that creator's tasks stay ungrouped and its head names only how many it started.
Open at first are the person's own card and, in a card, "Waiting" and "Running"; what the person opens or closes holds over a new read.
The head of a card ("started 15 tasks · 5 waiting · 2 running") and each group count the rows the read lists below the creator, the rule "started N tasks" already followed, and a cut read shows none of these counts (rule E-58).
