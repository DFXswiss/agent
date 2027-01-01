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
   The judge of the branches wakes it after each change of a cause.
   Every minute it looks at the open causes again, because an attempt fails and a pause ends by time alone.
   A cause it finds there although no event announced it is logged as a defect of the event's path.
3. **Who gets the order.**
   The first attempt goes to the task of the causing pull request when exactly one is named, every commit is known, and that task is open and no person stopped it.
   Otherwise the hub creates a task.
   Two pull requests that broke the branch together name no culprit, so they lead to one new task that names both.
4. **The owner of a new task** is the setting of the repository (`hub.core_branch_repair_owner`).
   Without one it is the owner of the task behind the newest pull request in question, in that task's workgroup.
   Without either no task is created, and the cause shows `no_owner`.
   An admin names only themself (`PUT /v1/orgs/{org}/repair-owner`), since the work runs on the accounts of that person.
   The right to write in the workgroup is checked again at each creation, and program, model and device follow the rules of a task that person starts.
5. **The task has no title**, because the title is sealed and the hub holds no key (ADR-1821).
   The session sets it from the order.
6. **The order travels as a notice of the kind `note`** (`agent_hub.notices.repair`).
   An older runner drops a notice of an unknown kind without a word, and that would be exactly the order nobody gets.
   It is listed for the newest main session of the task when that one ended its turn, and also when it waits in `prompt_delivering` without a prompt.
   A session started without a prompt never leaves that state by itself, so an order listed only for `idle` would never arrive.
   Names from GitHub stand in one JSON block that the text calls data, at most ten per list and 120 characters each.
7. **`infrastructure`: one re-run first.**
   The hub runs the failed jobs of each failed light run of the head again, once per cause, by the request table of ADR-1259.
   Only a light entry of the reviewed list qualifies, on a branch where that entry may be re-run.
   A run that never ended, a run outside the list, a refused request and a run that is red again lead to the order of a repair.
8. **`rows`: a run before a task.**
   An expired row that an open measuring run covers ties the repair to that run, until its pull request has ended.
   The hub starts no measuring run for it here: by day it has no right to ([ADR-2852](2852-the-hub-measures-develop-every-night.md)), and the renewal of rows before they expire is #4851.
   A missing or failed row, or an expired one without such a run, gets a repair task that is told to measure that row outside the CI.
9. **`staging` and `main`.**
   Their repair is ordered on `develop`, and the order forbids a push or a merge into them and a release.
   Only in a repository without a listed `develop` the order names the red branch itself.
   A cause with the same kind and a common check or row as an open repair of the repository shares that repair.
   When the repair on `develop` is over and the other branch is still red at the same commit, the cause shows `waits_for_release` and gets no order.
   The same holds when an attempt ended without a result while `develop` is green: then nothing is left to repair there.
10. **An attempt fails** when nobody took the order within an hour, when the task or its session ended, when its newest pull request closed without a merge, or when it rests for an hour without an open pull request while the cause is open.
    An end counts after ten minutes, because other parts of the hub restart a session first.
    An open pull request at rest is left to the guard of ADR-1517.
    There are three attempts with 30 minutes between them; then the cause shows `gave_up`, and a person is needed.
    A task that only rested is asked again; one that ended or did not take the order is not.
11. **The end.** When the cause ends, the repair ends, undelivered orders with it, and a task that got the order is told once.
12. **No order for `cancelled`:** a person or a newer run stopped it, and nothing is broken.
13. **Nothing else changes.** A red branch holds no merge, and neither `hub_leads` nor the mode `coordinator` is read.
14. **Audit.** Each step writes `branch.repair` with its reason in the same transaction.

## Consequences

- An ordered attempt starts one turn of a model, so a cause costs at most three; a branch that stays green or unchanged costs none.
- A cause without a pull request, such as a broken runner, needs the setting of the owner before the hub can order anything.
- A causing task that works for more than an hour does not take the order in that time; the next attempt then goes to a new task.
- When a measuring run begins only after the order, the task and the run may renew the same row.

## Alternatives

- **A kind of notice of its own**: refused, every runner before it would drop the order silently.
- **A setting that names any member**: refused, an admin would put another person's accounts to work.
- **Repeating the order until the branch is green**: refused, it costs turns without an end.
- **Repairing on `staging`**: refused, the next release would bring the defect back.
