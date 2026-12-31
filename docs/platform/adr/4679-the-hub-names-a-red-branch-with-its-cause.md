# ADR-4679: The hub names a red branch with its cause

Status: Accepted (2026-12-31), under rule [E-93](../KONZEPT.md#e-93): only the hub's synchronizer reads GitHub, and everything else reads what it stored.
It builds on the branches and checks of [ADR-1137](1137-the-hub-keeps-the-pull-requests-of-the-core-repositories.md).

- [KONZEPT](../KONZEPT.md): [E-93](../KONZEPT.md#e-93), [E-101](../KONZEPT.md#e-101), [E-105](../KONZEPT.md#e-105), [E-66](../KONZEPT.md#e-66), [E-67](../KONZEPT.md#e-67)
- Deviates from DESIGN.md: no
- Summary: The hub stores since when a listed branch is red, why, and which commit and pull requests brought each cause.
  It judges from its stored state only and says so where it does not know something.

(Numbered after its pull request, `adr/README.md`.)

## Context

On 2026-12-31 `develop` of DFXswiss/agent was red for hours, and nothing on the platform said why or since when.
First a row of the heavy test runs expired; an hour later two pull requests, each green alone, broke the type check together.
Both causes were open at the same time and ended one after the other.

The hub kept the result of a branch's checks (`hub.core_branch.ci`), but only to show it.
The orders for open pull requests start from pull requests alone, and the note about a red `develop` or `staging` named neither a time nor a cause.

## Decision

1. **The job `pulls.red_branches` judges every listed branch** (`agent_hub.pulls.redbranch`) from what the hub stores; it never asks GitHub.
   A push, a result of a check, the end of a workflow run, a merge and a new list wake it for the branches of that repository.
   Where a verdict only waits for a known time, the job is woken at that time.
   A sweep every minute stands behind it, because a row expires and a run gets stuck without any event.
   The sweep is a net and no way to the page: what it finds although an event brought it is logged as a defect of the event's path, with IDs only.
   What time alone brings, the first sweep after a start and an announcement still on its way are none.
2. **Which branches:** the listed branches of a listed core repository in effect.
   The other covered repositories of [ADR-4518](4518-the-pull-requests-page-covers-every-repository-of-every-webhook-owner.md) are none of them: the hub stores neither a branch nor a branch's checks of theirs.
3. **No verdict without a result:** while a check or a workflow run of the head has not ended, the state before stays.
   A run that a newer one replaced does not count, so neither does one cancelled by it.
   A cancelled run nothing replaced gets ten minutes for the push that cancelled it.
   A head whose checks passed is green at once when a workflow run of it ended and none is open; where the hub knows of no run of the head, it waits one minute for the next job.
   A run without a result is judged as infrastructure two hours (`stuck_minutes`) after its own start, so a new run on an old head leaves the branch as it is.
4. **Four kinds of cause**, any number of them at once: `code`, `rows` (a row of the two lists expired, is missing or names a failed run), `infrastructure` and `unclear`, each with a reason.
   Where the stored state does not prove a cause, it is `unclear`, never a guess.
   That holds for a check that ended in an error without judging, unless another cause explains it.
5. **A row that expires makes a green branch red**, since the next check of the branch fails for it.
   The hub compares the time a row stopped passing with the time the check of the lists ended or, if earlier, the time it first saw the head.
6. **Unknown closes nothing.**
   A head may leave a kind of cause open: the code behind a stopped run or behind a red list, the rows of a list the hub could not read.
   Such a head keeps an open cause of that kind until the checks or the list that named it pass, and it is no proof that a commit was free of the cause.
7. **What a check name means is a setting**, `hub.core_branch_rule` per repository.
   It says which statuses judge the lists, on which branches, which checks turn red with them, which checks judge no branch at all, such as a release gate, and after how long a run is stuck.
   The migration writes the row of dfxswiss/agent for every organization, so a repository listed later has it too; an organization's own row goes before it.
   Without a row a failed check counts as `code`, or as `unclear` where a row of a list fails as well.
8. **Each cause has its own origin**: the first commit with it, the last one without it, and the pull requests merged between them.
   With one origin per red phase, the pull requests of a second cause would never be named.
   The way back goes over `hub.core_branch_head`, from each head to the one a plain push named before it.
   After a forced push or a lost delivery the hub says that it does not know, and names no pull request.
   No commit brought a cause that began on a commit that was green before, nor rows that had all expired by their age, on whatever head the hub noticed them.
   No pull request stops a runner, so a cause `infrastructure` names none.
   Only rows of the mirror that the repository's own GitHub owner delivered count, for the runs as for the merges.
9. **What is stored:** one open red phase per branch (`hub.core_branch_red`) with its causes (`hub.core_branch_red_cause`), each with its begin and end.
   The same facts judged twice write nothing, and a pass without a change takes no lock.
   Opening, a change of the causes and closing are audited as `branch.red`, each with its reason; a phase opens by a red check, an expired row or a run that never ended.
10. **Where it shows:** `GET /v1/orgs/{org}/pulls/summary` answers it per branch, so the page of the repositories, the page of one repository and `agent-platform repo overview` show it without a new route of the API.
    A page shows one state per branch, the verdict, and the CI of the newest commit only while there is no verdict; `blocked` follows the same state.
    Of the checks, rows and pull requests a page shows ten each with their number; `evidence=all` answers all of them for the list page `/o/:org/repos/:owner/:name/branches`.
    No request computes anything.
11. **What it does not do:** it orders nothing, tells nobody and holds no merge.
    It reads no setting of a workgroup and no working mode.
    `store.episodes` is the read a later change starts from.

## Consequences

- The hub keeps no log of a run, so a broken runner that GitHub reports as `failure` reads as `code`.
- While the check of a list is red, a failure hidden inside a check that turns red with it shows only once the row is renewed.
- The heads before this release have no recorded order, so a branch that is red at the first pass has no last good commit.
- A pushed head that merged several pull requests at once names only the one whose merge commit it is.
- No route changes `hub.core_branch_rule` yet; a repository with other check names needs a migration until there is one.
- A cause names at most 200 checks, rows and pull requests; it counts all rows, and the page says so where some have no name.

## Alternatives

- **A setting in the code**: refused, a rule about a repository is a setting in the database.
- **Asking GitHub for the history of a branch**: refused, only the synchronizer reads GitHub ([E-93](../KONZEPT.md#e-93)).
- **Judging at the request**: refused, a page shows stored results ([E-101](../KONZEPT.md#e-101)).
- **The sweep as the way of a verdict to the page**: refused, an event reaches the page within a second ([E-105](../KONZEPT.md#e-105)).
