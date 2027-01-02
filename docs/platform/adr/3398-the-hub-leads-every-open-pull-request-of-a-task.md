# ADR-3398: The hub leads every open pull request of a task, also after a hand-back and while it waits for a person

Status: Accepted (2026-12-27), on the owner's order of that day that no open pull request may rest.
It amends [ADR-1417](1417-coordinator-mode-the-pull-request-process-on-the-hub.md): the addenda "The hand-back" and "The hub leads every pull request".
It amends [ADR-3371](3371-a-finished-pull-request-names-what-holds-it.md): the hub's hour of a finished head whose hold it cannot read.
Amended on 2026-12-28 by [ADR-1417](1417-coordinator-mode-the-pull-request-process-on-the-hub.md) (addendum "Whether the hub leads is a setting of the workgroup"): the hub leads where the setting `hub_leads` of the task's workgroup is on, in place of the switch `hub_leads_pulls`.

- [KONZEPT](../KONZEPT.md): [E-88](../KONZEPT.md#e-88), [E-76](../KONZEPT.md#e-76), [E-66](../KONZEPT.md#e-66), [E-87](../KONZEPT.md#e-87)
- Deviates from DESIGN.md: no
- Summary: A hand-back lasts only while the hub cannot lead the pull request, and is ordered again while nobody works on it.
  The wait of a pull request for a person holds Ready and the merge, and nothing before them.
  Three waits that had no end get one.

(Numbered after its pull request, `adr/README.md`.)

## Context

While the hub leads (`hub_leads_pulls`), some open pull requests of a task still got no job:

- A pull request the hub handed back got one job `hand_back` and then none for good, also once the hub could lead it.
  A reader that was throttled for ten minutes was enough.
- The wait of a pull request for a person (`hub.pull_person_wait`, `agent_hub.personwaits`) stopped every job, although [ADR-695](695-auto-merge-per-task-and-pull-request.md) (addendum of 2026-12-25) makes it hold only Ready and the merge.
  Its reviews, red checks and conflicts lay still until the person ended the wait.
- Three waits had no end: a Review 2 whose model the hub's reader never read, a finished head whose hold the hub could not read, and a finished head with a check run that never ends.

## Decision

1. **A hand-back ends once the hub can lead the pull request.**
   That is when the reader read it, its repository is coordinated, or a link ties it to the task.
   The next pass of `coordinator.sweep` then orders the head's first job like for every other pull request.
2. **A hand-back nobody works on is ordered again**, 15, 30, 60 and then every 120 minutes after its delivery, as [ADR-3364](3364-a-job-nobody-works-on-is-ordered-again.md) does for the hub's other jobs.
   A running subagent, a running operation or a change of any session of the task holds it back, for at most six hours (`CHECKS_WAIT`).
   Two kinds are left out:
   - A pull request the hub keeps in a coordinated repository: the guard of [ADR-1517](1517-no-open-pull-request-without-a-working-session.md) orders its session every hour.
   - A pull request without a link and without a row of the reader: the hub never learns that it was merged, so the job would come for ever.
3. **The wait for a person holds Ready and the merge alone.**
   Reviews, light checks, fixes, conflicts and the closing go on, and a task whose pull request has one is led like every other.
   The finished head then waits with the reason `person_wait` until the wait ends; the hub's own hour starts at that moment.
   The wait stays a person's decision, and no job asks a session to remove it.
4. **The three waits end.**
   - Review 2 is ordered after two hours (`FIX_WAIT`) as if there were none, when the model of an existing one is still not read.
     The time runs from the first sight of the unread one, also while the head waits for a re-run or a fix (amended on 2026-12-28).
   - A finished head whose hold the hub cannot read has the same hour as one that nothing holds.
   - A check run holds that hour back for at most six hours (`CHECKS_WAIT`).

There is no feature switch of its own: the rules hold while the hub leads a pull request.

### What the hub does not lead, and what keeps it from resting

| Case | Who watches it |
|---|---|
| The head adds nothing to its base | ADR-1517's guard, every hour, until the first push with a change |
| The task is closed | ADR-1517's guard, which opens it again and starts a session, also while the mode is on (ADR-1417, "The way back") |
| The mode went off (a person, the hub with the setting `hub_leads`), or the task chose the mode `monitor` | ADR-1517's guard; after the switch-off of `coordinator` at once |
| One of the two cases above, while another open task in the mode has the pull request | The hub, which leads it for that task (ADR-1417, "The way back") |
| A review of a release runs in the task | The bound of that run, then as every task |
| The task only pushed to the pull request or adopted it | ADR-1517's guard |
| The repository is not coordinated or not listed | The repeated hand-back (point 2) |

## Consequences

- A pull request that waits for a person reaches its finish meanwhile, so ending the wait is the only step left.
- ADR-1517's guard still leaves such a pull request alone.
  So one of a task outside the mode, for example one whose mode a person switched off, is not led until the wait ends.
- A hand-back of a pull request without a link still comes once.
- Auto-fix ([ADR-1088](1088-the-hub-orders-the-fix-of-a-conflict-as-priority-1.md)) leaves the conflict of such a pull request to the coordinator.
- No table, column, route or audit value changes.
  The state of a hand-back (JSON of `hub.task_mode.driver_state`) uses the fields `leads` and `reoffered` every job has, and that of a pull request one value more (`unread_since`), written only while it is set.
- A repeated hand-back can be handed into a running turn of the session, like every other job.
- A pass of a task with a hand-back costs one statement more, and two more for each one whose time has come.

## Alternatives considered

- **Give the pull request back for good, as before**: the owner's order rules it out.
- **Order a hand-back again also where the guard orders**: two orders of the same thing for one session.
- **End the wait for a person or give it a bound**: it records a person's decision, and only a person ends it.
