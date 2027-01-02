# ADR-2778: A session assigns who repairs an ignored list entry

Status: Accepted (2026-12-25), on the owner's orders of 2026-12-24 and 2026-12-25.
Amended by [ADR-3374](3374-a-new-ignore-of-a-test-row-names-its-repair-task.md) (2026-12-27): for a test run of this repository the assignment comes first, and the ignored entry names its task; a run that is red only for an overrun of 100 ms needs no assignment.
Amended by [ADR-5456](5456-the-hub-starts-the-task-that-repairs-an-ignored-row.md) (2027-01-02): the hub starts the assigned task.

- [KONZEPT](../KONZEPT.md): [E-66](../KONZEPT.md#e-66), [E-72](../KONZEPT.md#e-72), [E-76](../KONZEPT.md#e-76), [E-87](../KONZEPT.md#e-87), [E-91](../KONZEPT.md#e-91)
- Deviates from DESIGN.md: no
- Summary: The new operation `task.capture` assigns an ignored entry of a core repository's list of test results or response times to exactly one target: a task it captures, or an existing task or pull request.
  The hub keeps the repository, the list and the entry's name in the clear, and `GET /v1/orgs/{org}/repairs/{owner}/{name}` answers the open assignments.
  Once the target is closed or merged, the entry counts as assigned to nobody.

(Numbered after its pull request, `adr/README.md`.)

## Context

- A session that meets a red test run or a slow endpoint its change did not cause sets the entry aside and goes on; somebody has to repair it.
- No operation let a session capture that task: `person.request` ([ADR-351](351-agreements-with-people-on-the-platform.md)) captures one only for another person and refuses the task owner, and `task.todo_add` adds to the session's own task.
- Many sessions meet the same entry on the same day, and sometimes a task or a pull request already repairs it.
- A page is to show for each ignored entry who repairs it.

## Decision

1. `task.capture` takes `repo`, `list` and `entry`, and exactly one target: `title` and `text` for a new task, `task_id` for an existing task, or `number` for an existing pull request of the same repository.
   One operation serves all three; no parameter names a workgroup, an organization or a person.
2. A new task goes to the workgroup of the asking task and belongs to its owner.
   It reuses `person.request`: the runner seals the `task.meta`, the registration carries it, and `agent_hub.tasks.requests.create` captures the task with the audit row `task.create` of the session on behalf of the owner.
3. An existing target must be open and of the asking task's own workgroup, which its owner reads.
   A pull request belongs to the workgroup of its responsible task ([ADR-1137](1137-the-hub-keeps-the-pull-requests-of-the-core-repositories.md) section 6).
   Only a pull request of the entry's repository can renew that repository's list, so no other repository is taken.
4. The class is `ask`, as for `task.todo_add`, and a subagent may ask: nobody is asked a question or told anything.
5. The repository, the list and the entry's name reach the hub in the clear, because the page needs them.
   Only a listed and coordinated core repository of the organization is taken, whose name and pull requests the hub keeps in the clear already.
   The title and text of a task stay sealed.
6. `hub.entry_repair` holds one row per repository, list and entry by its primary key, for the whole organization, because the repository has one such list.
   The registration reads and writes the row under the audit lock every registration holds, so of two requests at the same moment the second finds the target of the first.
7. Whether a target is open is read from `hub.task.state` and `hub.core_pull.state`; no second state is kept, and GitHub is not asked.
   While it is open, a request answers it with `existing`, captures no task and assigns nothing, whatever target it names.
   A registration reads the entry once and both refuses and assigns by that read, because a target may close in between.
   Once it is closed or merged, the next request takes the row over; the history keeps the old target (E-66).
8. A target may be a task of a workgroup the reader does not read, since the key spans the organization.
   The answer then has `task_id` null, as the list of pull requests hides such a task.
9. A new assignment is `limit_exceeded` while 50 of the newest 200 the asking task made have an open target.
   Older ones do not count, so a task can have more than 50 open ones in all: no row is deleted, and the count runs under the audit lock.
   No operation quota exists, and the to-do list of a task has a bound of the same kind.
10. A refusal is an ordinary decision of the registration with an existing code: `params_invalid`, `not_found` or `limit_exceeded`.
11. The read is an endpoint of its own with the right `org:member`, as the reads of the core pull requests: no existing one answers by repository and entry.
    It pages over the rows and leaves out those with a closed target, so a page may hold fewer rows than its limit.
12. The asking task never waits for the target: its completion and the check for an early stop do not read it.

## Consequences

- The names of test runs and endpoints of the core repositories are readable in the hub's database and its backups.
- A person who reopens a closed task makes the entry assigned to it again while no newer target took the row over.
- A pull request counts as merged or closed once the hub has read that from GitHub in the background.
- A pull request without a responsible task cannot be named as a target.
- The hub cannot tell whether an entry is still ignored: the list is in the repository, and the page joins the two.
- A local agent captures a task with `agent-platform task capture` as before (E-91); that command does not know the entry.
  `agent-platform api GET /v1/orgs/{org}/repairs/{owner}/{name}` reads the assignments.

## Alternatives considered

- **Open `person.request` for the task owner**: it asks a person and holds the asking task open until the answer.
- **The dedupe slot of the operation**: it ends after a window of time, while the entry stays taken as long as its target is open.
- **The entry as a keyed tag**: the hub would read no name, but then no page of a repository could show the entries, and each workgroup would have its own assignment.
- **A second operation for an existing target**: two ways to write the same row.
