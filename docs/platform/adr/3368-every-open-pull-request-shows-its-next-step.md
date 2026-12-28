# ADR-3368: Every open pull request shows its next step

Status: Accepted (2026-12-27), on the owner's order of that day that no open pull request may rest.
It amends [ADR-1516](1516-open-pull-request-overview-from-an-organization-setting.md) section 10 (the rows of the list of every open pull request).
Amended by [ADR-3765](3765-the-platform-decides-who-reaches-a-repository.md) (2026-12-28): the list shows a member only the pull requests of repositories they reach, and an admin all of them.

- [KONZEPT](../KONZEPT.md): [E-101](../KONZEPT.md#e-101), [E-88](../KONZEPT.md#e-88), [E-93](../KONZEPT.md#e-93), [E-87](../KONZEPT.md#e-87)
- Deviates from DESIGN.md: no
- Summary: Each row of `GET /v1/orgs/{org}/pulls/open-all` names what happens next on the pull request, who has the step, since when and until when.
  A pull request nothing works on is shown as exactly that.
  A job works the answer out every five seconds and stores it, and the request reads the stored one.

(Numbered after its pull request, `adr/README.md`.)

## Context

- The order allows an open pull request four states: a running step with its end, a job ordered and delivered to a working session, a wait for one named event the hub watches, or a merge that lies with the owner.
- The list of every open pull request named who acts next from GitHub's facts only.
  It did not say whether anybody works on it, so a pull request at rest looked like one in work.
- The hub keeps everything needed: the coordinator's state of each pull request (`hub.task_mode.driver_state`), the sessions, the operations, its merge decision and its merge requests.

## Decision

1. The list gets one field per row, `work` (contracts/changes/PULLS-NEXT-STEP.md).
   There is no second list and no new route.
2. `agent_hub.coordinator.nextstep` derives it and decides nothing.
   Every bound is a constant of `agent_hub.coordinator.machine`, and a session or an operation counts for the pull request the machine itself ties it to (`store.Touches`).
   The rule exists once: which work the hub counts for a pull request is `store.attributed` and `store.work_on`, and when a job nobody works on is ordered again is `machine.again_at`, for a review job `machine.review_again_at`; the coordinator and the field call the same functions.
   Where the hub does not lead the workgroup ([ADR-3398](3398-the-hub-leads-every-open-pull-request-of-a-task.md)), the coordinator does not tell the pull requests of a task apart: a delivered review or fix job waits for all work of the task, and the field shows the same (amended on 2026-12-28, DFXswiss/agent#3748).
   A review that runs already holds the first review job; the field then names that subagent and never an operation (`machine._review_running`, amended on that day, DFXswiss/agent#3769).
   The first job of Review 2 can be held in the step of Review 1, so the kept state names the held run (`held_run` in the JSON of `hub.task_mode.driver_state`, a number, written only while it is held; no table and no column changes).
   Once that review ended, other work on the pull request is shown as work, without the review's end, until the coordinator's next pass (amended on that day after Review 2 of DFXswiss/agent#3769).
   While the machine waits for the re-run of a red check, running work is shown with the end of that wait (amended on that day after Review 2 of DFXswiss/agent#3769 and #3788).
   Where the end of a wait depends on facts the kept state does not hold, the machine names the end itself and the field shows it: `wait_until` in the JSON of `hub.task_mode.driver_state`, a time in UTC, written only for such a wait and cleared with it; no table and no column changes (amended on that day, DFXswiss/agent#3799).
   It decides nothing.
   Where no time ends the wait although the step's job alone would tell one, the same JSON holds `endless`, a boolean, and the field shows no end (amended on that day, DFXswiss/agent#3836).
   Before, the field worked every end out from the reason and the step, and reviews kept finding waits for which that was wrong.
   A state stored before that change has no `wait_until` until the coordinator's next pass; until then the field works the end out as before.
3. The first that holds is shown:
   1. the hub's merge runs or is queued;
   2. only the owner's merge is missing;
   3. an operation, a review, another subagent or the main session works on it;
   4. a job is ordered and on its way;
   5. the machine waits for a named event, or for work that may be for a delivered job though the hub cannot tie it to the pull request or ties it to another one ([ADR-3364](3364-a-job-nobody-works-on-is-ordered-again.md)), or for the end of the turn its undelivered job waits for ([ADR-3486](3486-every-pull-request-of-a-task-is-driven-in-parallel.md));
   6. a finished head only a person makes Ready or merges ([ADR-3371](3371-a-finished-pull-request-names-what-holds-it.md)) is the owner's as well;
   7. otherwise `idle`: nothing works on it.
4. An ordered job or a wait whose time passed is `idle`, too.
   A delivered job nobody works on is `idle` until the machine orders it again, and `until` names that time.
5. A finished head that waits for a person the hub keeps (`agent_hub.personwaits`) and a draft without a change are `idle`: the order knows no open step for a person.
   Before its finish that wait holds no job ([ADR-3398](3398-the-hub-leads-every-open-pull-request-of-a-task.md)), so the row shows the job.
   A finished head that waits for the hub's own Ready or merge names the time after which the coordinator gives its session the job (`machine.HUB_WAIT`).
   A label says nothing about it.
6. A time the hub does not know is null.
   A step or reason the module does not know is shown as `unknown` with the machine's word, and the read never fails for it.
7. A task of a workgroup the caller does not read shows `hidden`, as the list already hides that task.
   For that the hub stores two answers, one for a caller who reads every workgroup the answer names and one for every other.
8. The job `coordinator.next_steps` (`agent_hub.coordinator.nextstore`) works the answer out for every open pull request every five seconds and stores it in `hub.core_pull_next` when it changed ([KONZEPT E-101](../KONZEPT.md#e-101)).
   The request reads the stored row and computes nothing of it.
   `work` is null until the job stored the first answer of a new pull request.
   A pull request whose answer cannot be worked out keeps its last one and holds back no other.
   So does a page of 50 the database refused, for example for a deadlock; only a lost connection ends the pass.
   Nothing is asked of GitHub.

There is no feature switch.

## Consequences

- The list tells the pull requests at rest from those in work, for every member of the organization.
- Between the end of a turn and the machine's next pass a pull request is `idle` for some seconds; that is true at that moment.
- The answer is at most about five seconds and the length of one pass old, and the browsers of the organization are told when it changed.
- A new reason of the machine shows as `unknown` until it is added to the module, the contract and the client's texts.

## Not decided here

- What the machine does with a pull request that is `idle`: that is the machine's own work ([ADR-3364](3364-a-job-nobody-works-on-is-ordered-again.md) and the pull requests after it).

## Alternatives considered

- **Deriving the field in the request**: this was the first version of the change.
  The owner decided on 2026-12-28 (E-101) that every value a page shows is stored before the page asks for it.
- **Storing it with each write that changes it**: the answer also changes with the time alone, when a wait passes its bound, and with the writes of five areas.
- **A route of its own**: the client would have to join two answers of different moments.
- **Deriving it in the client**: the client computes no state (CONTRIBUTING, "The frontend shows what the database holds").
