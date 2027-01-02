# ADR-4983: The hub orders the repair of a red branch

Status: Accepted (2027-01-01), under rule [E-105](../KONZEPT.md#e-105): an event starts the work, and a timer stands behind it only as a safety net.
It builds on [ADR-4679](4679-the-hub-names-a-red-branch-with-its-cause.md), which names a red branch and its causes, and amends section 2 of [ADR-1467](1467-coordinator-triage-of-red-checks.md).

- [KONZEPT](../KONZEPT.md): [E-105](../KONZEPT.md#e-105), [E-101](../KONZEPT.md#e-101), [E-93](../KONZEPT.md#e-93), [E-66](../KONZEPT.md#e-66), [E-67](../KONZEPT.md#e-67)
- Deviates from DESIGN.md: no
- Summary: For every open cause of a red branch the hub orders one repair from a task and follows it until the branch is green.
  It tries at most three times, and where nobody can repair the cause the page says why.

(Numbered after its pull request, `adr/README.md`.)

## Context

Since ADR-4679 the hub knows that a listed branch is red, why, and which pull requests may have brought it.
Nobody acted on it: on 2026-12-31 `develop` of DFXswiss/agent stayed red for hours until a person looked.

## Decision

1. **One repair per cause.**
   `hub.core_branch_repair` holds one row per row of `hub.core_branch_red_cause`, by a unique key for ever.
   A cause that changes its commit or its checks is the same row, so it gets no second order.
   Every decision of a repository runs under one advisory lock, which is tried and never waited for; two hubs at once therefore order once.
2. **The job `redrepair.sweep` decides** (`agent_hub.redrepair`).
   The judge of the branches wakes it after each change of a cause and names the causes.
   What else a repair waits for wakes it as well, after its commit: the start of the session of an order, a re-run that GitHub did not take, a step or the end of a measuring run, and a new owner of the tasks.
   The start of a session may fall between the read of its state and the commit that names the wait for it, so the hub looks at the session once more after that commit.
   A look at the started sessions that fails is tried again after 5, 10, 20, 40 and 60 seconds, and a session that starts later is looked at on its own and never waits for that.
   Each further try halves the sessions that failed together, so the healthy ones get through and a failing one is alone in the end.
   After the last try one error says how many were given up; the look of every minute and the device's own question remain for them.
   Every minute it looks at the open causes again, because an attempt fails and a pause ends by time alone.
   A cause it finds there and no event announces within ten seconds is logged as a defect of the event's path; the announcement of another cause explains nothing.
   A branch that leaves the list gets no order from that moment on, and an open one is handed to nobody any more; the judge ends its causes within a minute, and their repairs end with them.
3. **Who gets the order.**
   The first attempt goes to the task of the causing pull request when exactly one is named, every commit is known, and that task is open and no person stopped it.
   Its owner must still have the right to write in the workgroup, at every attempt, because the work runs on the accounts of that person; else a new task gets the order.
   Its urgency is raised to priority 1 with that order, audited as `task.fields`; a person who lowers it later keeps the last word.
   Otherwise the hub creates a task, with priority 1 from the start.
   Two pull requests that broke the branch together name no culprit, so they lead to one new task that names both.
4. **The owner of a new task** is the first of these who still has the right to write in the workgroup it names:
   - (a) the setting of the repository (`hub.core_branch_repair_owner`);
   - (b) the owner of the task behind a pull request in question, the newest first;
   - (c) the owner of the task behind the newest pull request merged into `develop` of the repository from a task, read from the hub's stored state among the newest 50, when that person still has the right to write there as an active member;
   - (d) nobody: then no task is created, and the cause shows `no_owner`, or `no_right` when (a) or (b) named only people without that right.

   So an expired row or a broken run, which no pull request brought, gets a repair without any setting.
   The setting and the repairs follow one rule: a repository the organization lists and the hub coordinates.
   A repository the hub reads only for the overview ([ADR-1516](1516-open-pull-request-overview-from-an-organization-setting.md)) gets no repair.
   An admin names only themself (`PUT /v1/orgs/{org}/repair-owner`), since the work runs on the accounts of that person.
   The right to write in the workgroup is checked again at each creation, and program, model and device follow the rules of a task that person starts.
5. **The task has no title**, because the title is sealed and the hub holds no key (ADR-1821).
   The session sets it from the order.
   A session the hub starts for a repair begins with the reason `platform_branch_repair`, which no device reads.
6. **The order travels as a notice of the kind `note`** (`agent_hub.notices.repair`).
   An older runner drops a notice of an unknown kind without a word, and that would be exactly the order nobody gets.
   It is listed for the newest main session of the task when that one ended its turn, and also when it waits in `prompt_delivering` without a prompt.
   A session started without a prompt never leaves that state by itself, so an order listed only for `idle` would never arrive.
   The device is told to ask for its notices when the order is written, and when a session that started or worked at that time can take it (the job `redrepair.tell`, woken by the transition of the session).
   Names from GitHub stand in one JSON block that the text calls data, at most ten per list and 120 characters each.
7. **`infrastructure`: one re-run first.**
   The hub runs the failed jobs of each failed light run of the head again, once per cause, by the request table of ADR-1259.
   Only a light entry of the reviewed list qualifies, on a branch where that entry may be re-run.
   A run that never ended, a run outside the list, a refused request and a run that is red again lead to the order of a repair.
   A refusal that may pass by itself holds the repair back for ten minutes, once per cause.
8. **`rows`: a run before a task.**
   An expired row that a measuring run under way covers ties the repair to that run, the newest that does.
   An ended run covers it only while its pull request holds a sound result of the row that is not too old as well, by the rule of the renewals of ADR-2852: a row without a result, a red one or one the list did not take is not covered.
   Nobody but a person merges that pull request (ADR-2852 point 16), so while it is open the repair says `waits_for_merge` and names it.
   One hour after the begin of the cause, or after the end of the run where that is later, a task gets the order instead.
   The hub starts no measuring run for it here: [ADR-2852](2852-the-hub-measures-develop-every-night.md) says when it does, every night and to renew rows before they expire.
   A missing or failed row, or an expired one without such a run, gets a repair task that is told to measure that row outside the CI.
9. **`staging` and `main`.**
   Their repair is ordered on `develop`, and the order forbids a push or a merge into them and a release.
   Only in a repository without a listed `develop` the order names the red branch itself.
   A cause with the same kind and a common check or row as an open repair of the repository shares that repair, the one of `develop` first and else that of the other release branch.
   A run that was cancelled or runs again is shared with no branch, because it says nothing about the run of another one.
   When the shared repair is over, `develop` has it and the other branch is still red at the same commit, the cause shows `waits_for_release` and gets no order.
   The same holds when an attempt ended without a result, or its task was closed, while `develop` is green: then nothing is left to repair there.
10. **An attempt fails** when its session could take the order for an hour and did not, when the task or its session ended, when its newest pull request closed without a merge, or when it rests while the cause is open: for an hour without an open pull request, or with one that does not move on.
    A session that waits for a device or still starts there can take no order, however long that is: it uses up no attempt and leads to no further task.
    After ten minutes the repair names that wait as its reason, `waits_for_start`, on the page and in the CLI.
    Any pull request the task opened in the repository since the order counts as the repair, because the hub cannot tell from stored facts what a pull request is for.
    An end counts after ten minutes, because other parts of the hub restart a session first.
    A task the hub closes with the merge of its repair has an hour from that merge, because the checks of the branch end later than the task.
    A causing task that answered without a pull request is closed by [ADR-4681](4681-the-hub-closes-delivered-tasks.md) after 15 minutes, so its attempt ends as `task_closed` and the next one goes to a new task.
    That rule never closes a task without a prompt of a person, so a task the hub created for the repair stays open: its attempt ends as `no_pull` after an hour, and the same task gets the next one.
    An open pull request at rest is left to the guard of ADR-1517, which wakes the task.
    The attempt fails as `pull_rests` when that guard used up its wakes, or when the task rested for six hours without a break, whatever the guard waits for.
    There are three attempts with 30 minutes between them; then the cause shows `gave_up`, and a person is needed.
    A task that only rested is asked again; one that ended or did not take the order is not.
11. **The end.**
    When the cause ends, the repair ends, undelivered orders with it, and a task that got the order is told once, also when its device reports the order only after that end.
    A task the hub created whose order reached nobody, because the cause ended first or the attempt failed, is closed with its session, audited `task.close` with the reason `order_undelivered`.
    One with a prompt, an act of a person, an operation, a pull request or a turn stays open; who only looked at it did not use it.
12. **No order for `cancelled`:** a person or a newer run stopped it, and nothing is broken.
13. **Nothing else changes.**
    A red branch holds no merge, and neither `hub_leads` nor the mode `coordinator` is read.
14. **Audit.**
    Each step writes `branch.repair` with its reason in the same transaction.

## Consequences

- An ordered attempt starts one turn of a model, and the message that the cause is over one more, so a cause costs at most four; a branch that stays green or unchanged costs none.
- A cause without a pull request, such as an expired row or a broken runner, runs on the accounts of the person whose task brought the newest merged pull request; the setting names somebody else.
- While all devices are busy an order waits for its session without a limit, and the page says so.
- A causing task that works for more than an hour does not take the order in that time; the next attempt then goes to a new task.
- When a measuring run begins only after the order, or nobody merges its pull request within the hour, the task and the run may renew the same row.

## Alternatives

- **A kind of notice of its own**: refused, every runner before it would drop the order silently.
- **A setting that names any member**: refused, an admin would put another person's accounts to work.
- **Repeating the order until the branch is green**: refused, it costs turns without an end.
- **Repairing on `staging`**: refused, the next release would bring the defect back.
