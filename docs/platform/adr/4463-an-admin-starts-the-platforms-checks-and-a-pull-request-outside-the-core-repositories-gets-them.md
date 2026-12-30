# ADR-4463: An admin starts the platform's checks, and a pull request outside the core repositories gets them

Status: Accepted (2026-12-30), under rule [E-102](../KONZEPT.md#e-102): the platform is never stricter than GitHub for merges and comparable actions.
It amends [ADR-889](889-one-ci-start-rule.md) (who starts the platform's checks, and of which pull request) and [ADR-902](902-no-ci-before-review-1.md) (an admin's explicit start passes over a missing Review 1).
It amends [ADR-3478](3478-review-1-then-the-light-checks-then-the-heavy-runs.md) in the same point, [ADR-3726](3726-what-a-person-may-do-on-github-works-on-the-platform.md) ("Ready, checks and comparable actions") and [ADR-2807](2807-both-orchestrators-of-a-user-have-the-same-mission.md) section 4.
It carries out what [ADR-4405](4405-a-review-record-follows-the-true-head-and-an-admins-task-may-give-it.md) left open.

- [KONZEPT](../KONZEPT.md): [E-102](../KONZEPT.md#e-102), [E-59](../KONZEPT.md#e-59), [E-93](../KONZEPT.md#e-93)
- Deviates from DESIGN.md: no
- Summary: `pr ci-start` works for every pull request the hub keeps, for an admin in every workgroup and past a missing Review 1.
  Every refusal names what to do next.

(Numbered after its pull request, `adr/README.md`.)

## Context

On 2026-12-28 an administrator could not start the checks of a pull request in a repository the organization does not list, whose head lay in a fork.
The hub kept it, because a task had created it through the platform.

| Refusal | Where | Cause |
| --- | --- | --- |
| `ci_start_not_kept` | `src/agent_platform/cistart.py`, `_workgroup` | the command looked for a core pull request alone |
| `404 not_found` with `--wg` | `src/agent_hub/cistart/store.py`, `PULL` | the hub read `hub.core_repo` and `hub.core_pull` alone |
| `403 forbidden` with `--wg` | the same file, `create` | the right was write access in that workgroup, whoever asked |
| `409 review1_missing` | the same function | the rule had no way past it for an admin |
| `403 mode_needs_instruction` | `src/agent_hub/cistart/store.py` | right for a session, but it named no way |

What such a start can start: the checks of the base's `.agent/ci.json`, by the platform's CI controller of a device of the workgroup.
A controller serves only the repositories of its own configuration, and only pull requests a session of the platform created or a release rule names.
A head in a fork is no obstacle, because the controller attributes the pull request by the session that created it.
The hub does not know which repositories a controller serves.

## Decision

### Outside the core repositories

1. The hub judges a start by the row it keeps of the pull request (`hub.pull_record_pull`): state, head, and the Review 1 record that decides for that head.
   A repository the organization lists is judged by its core rows alone, as before.
2. The start is given in the workgroup that bears the checks.
   That is the one whose session created the pull request, as the creating device named it (`hub.pr_link_pull`, `hub.pr_involvement`).
   A name a member gave by hand proves no creation.
   Where the hub knows no creation it is the workgroup of the row's task, so one always exists.
3. The device reads such a start in a list of its own (`outside`) with its workgroup.
   The controller compares it with the one that bears the head's run and ends another one `other_workgroup`.
   It ends the start `not_from_session` when no session of the platform created the pull request, because nobody bears its checks then.
4. A controller that does not serve the repository reports `repository_not_served` on its next poll.
   That ends nothing, because another controller may serve it.
   The start reads `unserved` from then on, and the command names the repository's own GitHub workflows as the way.

### An admin of the organization

5. An admin starts checks in every workgroup of the organization that is not archived, without a grant in it.
   The hub decides it from its own rows at the write (`agent_hub.orgs.rights`), and the audit marks such a start (`by_admin`) with the workgroup.
6. `past_review` (`pr ci-start --past-review`) starts the named checks of a head whose Review 1 is missing.
   Only an admin gives it, by themselves or by their local agent or hosted orchestrator, which act for them ([ADR-1528](1528-the-hosted-orchestrator-may-do-what-its-user-may.md), [ADR-1822](1822-an-authorized-agent-tells-the-hub-to-merge-now.md)).
   A session of a task never does.
7. The audit names who passed over which rule (`passed_over`), and the start it points to names the pull request, the head and the checks.
   Where the Review 1 is there, nothing is passed over and the start is an ordinary one.
8. The bypass covers this one rule.
   The pull request is open and the head is the one the hub keeps, for an admin as for everybody.
   A start of another head is refused `not_the_head` and stored in no form, because nobody could judge that head.
9. The bypass ends with the checks it starts.
   The review stays missing for Ready, the merge, the automatic merge, the light checks that start by themselves and every later order.

### The controller

10. An admin's start releases exactly the checks it orders, each once, under one key.
    The release belongs to the head, the definition and the bearing workgroup it was given for, and ends when one of them changes.
    A check that waits already takes the release when its run begins, whether or not the poll has applied the start by then.
    A retry of the platform, a rerun and any other start of the same check wait for the Review 1 again.
11. The release is written to the ledger as spent before the check goes to the runner, and the write counts only once the file and its directory are on the disk.
    While that fails nothing starts, and the status names it (`ledger`).
12. The ledger keeps for each ordered check the workgroup it was ordered for.
    When the head is attributed to another workgroup later, only that check waits, and a start of a different check does not release it.

### What a refusal says

13. A pull request the hub keeps is never answered `404`.

| Answer | Meaning | Next step |
| --- | --- | --- |
| `404 not_found` | no such workgroup, or a pull request nobody keeps | check the reference; it is kept once a session works on it |
| `403` `wg_write` | neither write access nor admin | a member who writes there, or an admin |
| `403` `org_admin` | `past_review` by somebody else | without it after the Review 1, or an admin |
| `403` `wg_archived` | the workgroup is archived | GitHub's own workflows, or a new pull request |
| `403 mode_needs_instruction` | a session asked | `ci.rerun`; the user or their orchestrator |
| `409` `not_coordinated` | the hub reads the repository for its overview only | the repository's GitHub workflows |
| `409` `no_task` | no task is linked | a session of a task takes it over |
| `409` `other_workgroup` | another workgroup bears the checks | the workgroup the answer names (`wg_id`) |
| `409` `not_open`, `not_the_head`, `duplicate` | as before | reopen; the current head; the open start |
| `409` `review1_missing` | no clean Review 1 of this head | review it, or an admin with `--past-review` |

The answer names the other workgroup only to an admin or a member who may read it.
Every member of the organization reads the kept pull requests anyway, so the new answers tell nobody of one they may not know.
A session's `ci.rerun` stays as it was: its task's own pull requests alone concern it.

## Mixed versions and rollback

The migration `20261230054312_ci_start_past_review` only adds two columns and widens a check.
The hub before this decision names its columns, so it reads and writes as before:

| Statement of the previous hub | An outside start | An admin's start past the review rule |
| --- | --- | --- |
| `PULL`, a new start | none: `404 not_found` as before | an ordinary start needs the Review 1 |
| `OPEN_HEAD`, the duplicate | never asked for one | an open one makes a second start a duplicate |
| `OPEN_OF_WGS`, the device's read | not listed | in `starts`; the controller holds it for the Review 1 |
| `END`, `ONE`, the device's end | matches none: `409 not_open` | ends it as an ordinary one |
| `OF_PULL`, the page | reads `not_open` | shown without the mark |
| `OUTDATED`, `LOCKED`, the job | ended `not_open` | ended as an ordinary one |
| `INSERT` | writes none | `past_review` false by its default |

An older runner or controller ignores the two new lists, so such a start expires after an hour and never runs unchecked.
An older hub refuses the field `past_review` and the new reasons with `400 request_invalid`.
The controller then ends the start with the reason that hub knows.

No statement of this decision reads GitHub or makes a row due for a read of it ([E-93](../KONZEPT.md#e-93)).
It writes `hub.ci_start` and `hub.audit` alone, and no job that reads GitHub picks its rows by either.

## Limits

- A head pushed past the platform is `not_the_head` until the hub's next read, also for an admin; the step is to ask again some minutes later.
- An `unserved` start is only known after a controller's poll; with no controller in the workgroup at all the start expires after an hour.
- While the review comments decide (`records_decide` off), the hub knows no Review 1 outside the core repositories: a member's start there is `review1_missing`.
- A release pull request no task leads is `no_task` for an ordinary start; its ended checks run again with `--rerun`.
- An archived workgroup has no way back, so its pull requests get no checks of the platform.

## Alternatives

- Store a start of a head the hub does not keep and let it wait: it was built first and removed.
  An admin's bypass at such a head became an ordinary start, and every reader had to know a start that may not start yet.
- Keep the creating workgroup in a column of the row: a second truth beside the links, which name it already.
- End a start `repository_not_served` with the first controller's report: with two controllers in a workgroup it would end a start the other one serves.
- Let the hub keep which repositories each controller serves: a new report of every device for one sentence, while the next poll says it.
- One workgroup per pull request in the ledger: a start of one check by a second workgroup then released what the first one had ordered.
