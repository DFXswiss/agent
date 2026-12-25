# ADR-2778: A session captures the task that repairs an ignored list entry

Status: Accepted (2026-12-25), on the owner's order of 2026-12-24.

- [KONZEPT](../KONZEPT.md): [E-66](../KONZEPT.md#e-66), [E-72](../KONZEPT.md#e-72), [E-76](../KONZEPT.md#e-76), [E-87](../KONZEPT.md#e-87), [E-91](../KONZEPT.md#e-91)
- Deviates from DESIGN.md: no
- Summary: The new operation `task.capture` captures a task in the workgroup of the asking session's task, for that task's owner and without an assignee.
  It names an ignored entry of a repository's list of test results or response times, and an entry has at most one open task.
  A second request answers the open task.

(Numbered after its pull request, `adr/README.md`.)

## Context

- A session that meets a red test run or a slow endpoint its change did not cause sets the entry aside and goes on; somebody has to repair it.
- No operation let a session capture that task: `person.request` ([ADR-351](351-agreements-with-people-on-the-platform.md)) captures one only for another person and refuses the task owner, and `task.todo_add` adds to the session's own task.
- Many sessions meet the same entry on the same day.

## Decision

1. `task.capture` takes `repo`, `list`, `entry`, `title` and `text`.
   No parameter names a workgroup, an organization or a person: the task goes to the workgroup of the asking task and belongs to its owner.
2. It reuses `person.request`: the runner seals the `task.meta`, the registration carries it, and `agent_hub.tasks.requests.create` captures the task with the audit row `task.create` of the session on behalf of the owner.
3. The class is `ask`, as for `task.todo_add`, and a subagent may ask: nobody is asked a question or told anything.
4. The entry reaches the hub as a keyed tag, neither in plaintext nor as a plain hash.
   The hub needs equality only, and names of repositories and tests are content it does not read elsewhere either.
   A plain hash of such a name could be guessed by whoever reads the database.
   The tag is the dedupe tag of 04-crypto.md section 4.10 over repository, list and entry, so no new key or construction exists.
5. The registration names one tag per epoch of the workgroup key the device holds, and the hub keeps a row per epoch.
   A rotation of the key therefore opens no second task.
6. `hub.repair_task` holds one task per workgroup, epoch and tag by its primary key.
   The registration reads and takes the row under the audit lock every registration holds, so of two requests at the same moment the second finds the task of the first.
   The row is taken over only once its task is closed; the history keeps the old one (E-66).
7. At most 50 open tasks captured this way belong to one asking task; a new entry beyond is `limit_exceeded`.
   No operation quota exists, and the to-do list of a task has a bound of the same kind.
8. The asking task never waits for the captured one: its completion, the check for an early stop and the hint of an answer read `person.request` alone.

## Consequences

- The hub cannot tell which entry a task repairs; the last line of the task's sealed description does, for whoever may read it.
- A person who reopens a closed repair task after a newer one was captured has two open tasks for the entry.
- A device that holds none of the epochs named so far opens a second task for an entry.
- A local agent captures a task with `agent-platform task capture` as before (E-91); that command does not know the entry.

## Alternatives considered

- **Open `person.request` for the task owner**: it asks a person and holds the asking task open until the answer.
- **The dedupe slot of the operation**: it ends after a window of time, while the entry stays taken as long as its task is open.
- **The entry in plaintext**: simpler to read for the hub, but the first name of a repository's test in its database.
