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
   A push, a result of a check and a new list wake it for the branches of that repository.
   A sweep every minute stands behind it, because a row expires and a run gets stuck without any event.
2. **Which branches:** the listed branches of a listed core repository in effect.
   The other covered repositories of [ADR-4518](4518-the-pull-requests-page-covers-every-repository-of-every-webhook-owner.md) are none of them: the hub stores neither a branch nor a branch's checks of theirs.
3. **No verdict without a result:** while a check or a workflow run of the head has not ended, the state before stays.
   A run that a newer one replaced does not count, so neither does one cancelled by it.
   A cancelled run nothing replaced gets ten minutes for the push that cancelled it, and a head is green only one minute after its last check passed.
   A run without a result after two hours (`stuck_minutes`) is judged as infrastructure.
4. **Four kinds of cause**, any number of them at once: `code`, `rows` (a row of the two lists expired, is missing or names a failed run), `infrastructure` and `unclear`, each with a reason.
   Where the stored state does not prove a cause, it is `unclear`, never a guess.
5. **A row that expires makes a green branch red**, since the next check of the branch fails for it.
   The hub compares the time a row stopped passing with the time the check of the lists passed.
6. **What a check name means is a setting**, `hub.core_branch_rule` per organization and repository: which statuses judge the lists, on which branches, and which checks turn red with them.
   The migration writes the row of dfxswiss/agent.
   Without a row a failed check counts as `code`, or as `unclear` where a row of a list fails as well.
7. **Each cause has its own origin**: the first commit with it, the last one without it, and the pull requests merged between them.
   With one origin per red phase, the pull requests of a second cause would never be named.
   The way back goes over `hub.core_branch_head`, from each head to the one a plain push named before it.
   After a forced push or a lost delivery the hub says that it does not know, and names no pull request.
   A cause that began on a commit that was green before came with no commit.
8. **What is stored:** one open red phase per branch (`hub.core_branch_red`) with its causes (`hub.core_branch_red_cause`), each with its begin and end.
   The same facts judged twice write nothing.
   Opening, a change of the causes and closing are audited as `branch.red`, each with its reason.
9. **Where it shows:** `GET /v1/orgs/{org}/pulls/summary` answers it per branch, so the page of the repositories, the page of one repository and `agent-platform repo overview` show it without a new route.
   No request computes anything.
10. **What it does not do:** it orders nothing, tells nobody and holds no merge.
    `store.episodes` is the read a later change starts from.

## Consequences

- The hub keeps no log of a run, so a broken runner that GitHub reports as `failure` reads as `code`.
- While the check of a list is red, a failure hidden inside a check that turns red with it shows only once the row is renewed.
- The heads before this release have no recorded order, so a branch that is red at the first pass has no last good commit.
- A pushed head that merged several pull requests at once names only the one whose merge commit it is.
- No route changes `hub.core_branch_rule` yet; a repository with other check names needs a migration until there is one.

## Alternatives

- **A setting in the code**: refused, a rule about a repository is a setting in the database.
- **Asking GitHub for the history of a branch**: refused, only the synchronizer reads GitHub ([E-93](../KONZEPT.md#e-93)).
- **Judging at the request**: refused, a page shows stored results ([E-101](../KONZEPT.md#e-101)).
