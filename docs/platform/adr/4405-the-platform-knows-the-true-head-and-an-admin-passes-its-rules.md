# ADR-4405: The platform knows the true head of a pull request, and an admin passes its review rules

Status: Accepted (2026-12-29), under rule [E-102](../KONZEPT.md#e-102): the platform is never stricter than GitHub for merges and comparable actions.
It amends [ADR-3726](3726-what-a-person-may-do-on-github-works-on-the-platform.md) ("Ready, checks and comparable actions"), [ADR-889](889-one-ci-start-rule.md) and [ADR-902](902-no-ci-before-review-1.md) for the start of the platform's own checks.
It also amends the rules of [pull-request-records.md](../pull-request-records.md) on the head and the task a review record is checked against.

- [KONZEPT](../KONZEPT.md): [E-102](../KONZEPT.md#e-102), [E-76](../KONZEPT.md#e-76), [E-91](../KONZEPT.md#e-91), [E-93](../KONZEPT.md#e-93)
- Deviates from DESIGN.md: no
- Summary: another head than the kept one refuses no review record before a read of GitHub decided it, a task of an admin records a review of any task's pull request, and an admin starts the platform's checks of a head without its Review 1, all of it audited.

(Numbered after its pull request, `adr/README.md`.)

## Context

On 2026-12-28 a pull request in a repository the organization does not list, with its head branch in a fork, could not get past the platform.
Three refusals held it, while GitHub would have let an administrator act:

| Refusal | Where | What it was |
| --- | --- | --- |
| `not_core` for a review from a second task | `src/agent_hub/operations/review_records.py`, `_outside_refused` | an intended rule with a false text and no way past it |
| `stale_head` for the head GitHub showed | the same function; `src/agent_hub/records/outside.py`, `note` | a defect: only a registration moved the kept head |
| `ci_start_not_kept`, `404`, `403` for a start | `src/agent_platform/cistart.py`; `src/agent_hub/cistart/store.py` | a gap: only core pull requests were known |

The hub's reader read the pull request again and again, but it never took the head it read into the row the records are checked against.
The text of the first refusal said that the hub keeps no row, although it kept one of another task.

## Decision

### The kept head follows GitHub

1. The row of a pull request outside the core repositories (`hub.pull_record_pull`) takes the head from three sources.
   They are the registrations of a creation, push or rebase, the hub's own read, and a read of the session that gives the verdict.
2. The runner names with a verdict's record the newest `github.get_pull_request` of the same task and pull request, with the head GitHub showed.
   The hub finds that operation in its own table and uses its own times of it, so no device's clock decides.
   This is the way for a repository the hub's App may not read, and for a head branch in a fork.
3. A read moves the head only when it began after every read and registration the row keeps, and at the earliest five minutes after the last registration.
   Within those minutes GitHub may still show a read the head from before the push.
   So no read moves the row back, and a read writes no new row, no task and no workgroup.
4. Another head than the kept one refuses nothing by itself.
   The hub asks its reader for the pull request and answers `503 unavailable` with `Retry-After`; the runner sends the same registration again.
   No request waits for GitHub, and nothing is stored meanwhile.
5. `stale_head` answers only when a read that began after the verdict came does not name its head, when the wait ended, or when the hub cannot read the pull request.
   The wait ends after 7 minutes outside the core repositories and after 90 seconds in one.
   The refusal names the kept head and the next step.
6. A pull request of a core repository follows the same rule through the reader's queue, for a review record and for a visual review record.

### Who gives a review record

1. The records of a pull request outside the core repositories come from the sessions of its task.
   A verdict from another task is accepted without a record as `other_task`, and its text names the task the pull request belongs to.
2. A session whose task belongs to an active admin of the organization gives the record of any task's pull request of that organization.
   The record names the giving session and task and decides as one of the pull request's own task; its to-dos open there.
3. The audit row of such a verdict names the pull request's task and the admin.
4. `not_core` stays for a pull request the hub keeps no row of, and says how it gets one.

### The start of the platform's checks

1. `pr ci-start` starts the checks of a pull request outside the core repositories too, judged by its row.
   The command finds the workgroup by itself.
2. An admin of the organization starts checks, and reads the starts, in each of its workgroups that is not archived.
   This is the reach an admin already has for a workflow run.
3. `past_review` (`--past-review`) starts the checks of a head without its Review 1.
   Only an admin gives it, explicitly, and never a session (`mode_needs_instruction`).
   The start is stored and audited as `pr.ci_start` with `passed_over` `review1_missing`; when the review was there, it is an ordinary start.
4. The CI controller lifts its hold for exactly that head and keeps this in its ledger.
   The device reads these starts in a list of their own, so a controller from before this decision takes none, and the start expires.
5. `not_the_head` names the head the hub keeps.

## Limits

- The start past the review rule passes over that one rule.
  The open pull request, its current head and an open start of the same head stay conditions.
- The review stays missing for Ready and for the hub's merge; a person passes over it there with their own act ([ADR-3726](3726-what-a-person-may-do-on-github-works-on-the-platform.md)).
- It starts the platform's own checks only.
  A GitHub workflow is started with `workflow-run start` or a person's act.
- Whether the platform's controller serves a repository at all is the setting of the controller.
  A start in another repository expires after one hour.
- A session's `ci.rerun` outside the core repositories stays refused (`not_ended`), because the hub keeps no ends of its checks.
- A pull request nobody created, pushed to or rebased through the platform has no row, so it has neither a record nor a start.

## Alternatives

- Take the head from the review itself: a device could then name any head, and a record would stand at a head GitHub never had.
- Keep a row for every pull request a session reads: the hub would learn in clear which outside repositories a session only reads ([ADR-650](650-from-a-pull-request-to-every-involved-task-and-session.md)).
- Read GitHub inside the registration: it breaks the time limit of [ADR-1191](1191-every-hub-api-call-answers-within-100-ms.md).
- Give the record of another task's pull request to everybody: a review would then decide for a task whose members never asked for it.
