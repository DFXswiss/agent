# ADR-4679: The hub names a red branch with its cause

Status: Accepted (2026-12-31), under rule [E-93](../KONZEPT.md#e-93): only the hub's synchronizer reads GitHub, and everything else reads what it stored.
It builds on the branches and checks of [ADR-1137](1137-the-hub-keeps-the-pull-requests-of-the-core-repositories.md).
Amended by [ADR-4979](4979-the-responsible-people-hear-once-of-a-red-branch.md): the hub tells the responsible people of a red phase and of its end.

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
   A push, a result of a check, the end of a workflow run, a merge, a new list and a change of the listed branches wake it for the branches of that repository.
   It ends the red phase of a branch taken off the list on that way too.
   Where a verdict only waits for a known time, the job is woken at that time.
   A sweep every minute stands behind it, because a row expires and a run gets stuck without any event.
   The sweep is a net and no way to the page: what it finds although an event brought it is logged as a defect of the event's path, with IDs only.
   What time alone brings, the first sweep after a start or after a lost connection to the mirror process, and an announcement still on its way are none.
   Time alone brings only the end of a wait and a row that expired, each since the last sweep and where nothing else is new.
   A run first seen after its time and a pull request named late beside a timeout are the work of an event.
   A merge names its pull request in an open cause at once, also while the newest commit has no verdict yet.
   That holds for a cause `rows` as well, whose first and last good commit stay as they are then.
   A branch another transaction holds is not waited for: the job takes its repository again after 1, 2, 4, 8 and 16 seconds, and then with the sweep.
   Such a branch stands for itself alone: what the sweep finds meanwhile on another branch of the repository is logged as ever.
   The same holds for a wrong `blocked`: it is logged unless every branch that began or ceased to block the repository since the last look explains itself (#5785).
   What a pass between two sweeps finds, woken by such a retry or by a known time, is logged in the same way, because no later sweep finds it again.
   A change of the listed branches also goes to the organization's pages with its commit, whatever the verdict on them was.
   That change and the one of `blocked` send their message in the transaction itself, so a hub that stops right after the commit loses neither.
   Where the answer of the commit that changes `blocked` is lost, a verdict of the same pass is sent once more, because nobody knows whether the first message went out.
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
   This one boundary opens the cause and ends it: a check that passed ends the cause of an expired row only on a head the hub saw after the row had expired.
6. **Unknown closes nothing.**
   A head may leave a kind of cause open: the code behind a stopped run or behind a red list, the rows of a list the hub could not read.
   Such a head keeps an open cause of that kind until the checks or the list that named it pass, and it is no proof that a commit was free of the cause.
   A cause of the code that only `platform tests`, `check` and `light checks of develop` named is hard to end that way, because the same three fail with a red list as well.
   A run started by hand adds two statuses that belong to them: `platform-pr-check / check (workflow_dispatch)` and `platform-static / static (workflow_dispatch)`.
   Here one fact helps: `platform-pr-check.yml` posts the two list statuses only after JSON, Markdown, lint, format and types passed.
   So a cause named while they were missing (`before_lists`) is over once both stand; both, because `platform-heavy-results-check.yml`, started by hand, posts one of them without these steps.
7. **What a check name means is a setting**, `hub.core_branch_rule` per repository.
   It says which statuses judge the lists, on which branches, which checks turn red with them, which checks judge no branch at all, and after how long a run is stuck.
   It also says whether the list statuses prove the steps before them (`lists_after_checks`, point 6); without the setting they prove nothing.
   The migration writes the row of dfxswiss/agent for every organization, so a repository listed later has it too; an organization's own row goes before it.
   In it four workflows and their jobs judge no branch: the release gate, the check of a release's source, the release automation (`Create Release PR`), and the gate after a review.
   The job `dispatch light checks` of that last one stands on the head of the default branch for every comment on a pull request.
   The job `heavy results check run` only repeats the status its workflow posts.
   Without a row a failed check counts as `code`, or as `unclear` where a row of a list fails as well.
8. **Each cause has its own origin**: the first commit with it, the last one without it, and the pull requests merged between them.
   With one origin per red phase, the pull requests of a second cause would never be named.
   One cause of a kind is open at a time, and a head ends it only where it proves it over.
   Then another defect of that kind is a new cause with its own origin; until then that one waits and joins no origin.
   For a cause that failed checks named, each of these checks counts by its result on the new head:

   | A check that named the cause | The cause |
   |---|---|
   | still fails, also beside other failed checks | goes on, by the checks that still fail |
   | passed | no longer has this check, and is over with none left |
   | is cancelled, stopped, still open or in error | goes on |
   | is not there, on a head with such a run or a red list | goes on |
   | is not there, on a complete head | no longer has this check, and is over with none left |

   The checks that turn red with a list (the carriers) say less, so where they alone named the cause these rows go first:

   | The carriers on the new head | The cause |
   |---|---|
   | one of those that named it passed | is over, since the defect turned that one red |
   | they fail, both list statuses stand, the cause is from before them | is over (point 6) |
   | they fail with a red list, the cause showed beside the statuses | goes on, since the list may hide it |
   | they fail before the lists, the cause showed beside the statuses | gives way to the defect that stops them now |
   | they fail with another check beside them | goes on where none of the rows above ends it |

   Not every defect turns every carrier red: `platform-static / static (workflow_dispatch)` stands for the static checks and the steps before them, and passes when only the consistency tests fail.
   So it names no defect of the consistency tests, and where it passes it ends only a cause it named itself.

   A failure on a commit that was green before (`passed_before`) counts by the first table on the next commits too, so it blames none of them; a check that fails beside it there is a cause `code` of its own.
   A cause `rows` counts by the rows that came with it alone:

   | The rows that came with the cause | The cause |
   |---|---|
   | one still fails | goes on; the rows that fail beside it are marked as late |
   | their list was not read and its check did not pass | goes on with them, and the head proves nothing about any other row |
   | the check of their list passed, and for an expired row on a head seen after it expired (point 5) | is over |
   | the check of their list has no result, and the list was read | is over once none of them fails there |
   | a broken one is renewed, and only rows that expired by their age are left | goes on; the origin is looked up again and blames no commit, unless a row had expired before the last good one |
   | none of them is left, and a late row may still fail | is over; the late row begins a cause of its own |
   | no commit brought them, and a row fails beside them that did not expire | is over, because a commit brought that one |
   | the check of a list named it, and the hub knows no row of that list | goes on until this check passes, also when the rows of the other list are renewed |
   | they were never read, and a later head shows the rows | goes on with them; with no older row left the origin is looked up again from that head |
   | the check of another list fails only on a later head | goes on or ends by its own rows; that check is marked as late and then begins a cause of its own, unless it passed |

   A cause `infrastructure`, and any other `unclear` one, goes on while the head names it by one of the same checks.
   The way back goes over `hub.core_branch_head`, from each head to the one a plain push named before it.
   An earlier head with a cause of the same kind need not have had this one, so its own stored checks tell: passed there, failed there, or not known.
   A head that was green counts as free only of the kinds its green verdict did not leave open (`hub.core_branch_head.green_kinds`), so one that was green with an unknown list is no proof about its rows.
   An earlier head is free of a row where the check of its list passed there.
   Where that check failed, it had the cause only if the hub knows no row of the cause; else another row of the list may have failed there.
   Beside that the head judged before counts as free of a row only where the hub read the list there; else the way goes past that head.
   After a forced push or a lost delivery the hub says that it does not know, and names no pull request.
   When the first red commit of an open cause is no longer on the way back from a new head, the hub looks the origin up again from that head.
   No commit brought a cause that began on a commit that was green before, nor rows that had all expired by their age, on whatever head the hub noticed them.
   No pull request stops a runner, so a cause `infrastructure` names none.
   Only rows of the mirror that the repository's own GitHub owner delivered count, for the runs as for the merges.
9. **What is stored:** one open red phase per branch (`hub.core_branch_red`) with its causes (`hub.core_branch_red_cause`), each with its begin and end.
   The same facts judged twice write nothing, and a pass without a change takes no lock.
   Opening, a change of the causes and closing are audited as `branch.red`, each with its reason; a phase opens by a red check, an expired row or a run that never ended.
10. **Where it shows:** `GET /v1/orgs/{org}/pulls/summary` answers it per branch, so the page of the repositories, the page of one repository and `agent-platform repo overview` show it without a new route of the API.
    A page shows one state per branch, the verdict, and the CI of the newest commit only while there is no verdict; `blocked` follows the same state.
    Of the checks, rows and pull requests a page shows ten each with their number; `evidence=all` answers all of them for the list page `/o/:org/repos/:owner/:name/branches`.
    That list page also names each red branch with since when and its causes, so a branch red without any check, row or pull request shows why as well.
    `blocked` and the numbers of the checks and pull requests are stored with the verdict (hub migration `20270101073000_core_branch_stored_figures`), so no request works out a verdict or one of them.
    A pass waits for no repository another transaction holds while it stores `blocked`: it takes it again as it does a held branch (point 1), and its verdicts reach the page and the responsible people before.
    After its commit the pass compares what it stored with the verdicts once more, because two hubs run beside each other during a rollout and neither sees what the other has not committed.
    That migration runs in one transaction with the others of its release, which keeps the locks of all of them.
    The migrations `20270101030200_quota_shown_lock_order`, `20270101030300_core_branch_notice_lock_order`, `20270101030400_core_branch_repair_lock_order` and `20270101030500_core_branch_lock_order` come before them, and the first takes every table they lock against a running hub together, so a migration and a request never wait for each other.
    It added the two tables of the readings that [ADR-4686](4686-a-refusal-of-the-model-provider-never-leaves-a-task-standing.md) changes, and the second those of the notices.
    The third added the tables of [ADR-4983](4983-the-hub-orders-the-repair-of-a-red-branch.md); like it, the first two queue for a vacuum of their tables before, which gives way only to somebody who queues.
    A migration that joins the same release and locks a further table needs a lock step of its own before these, because a migration that ran anywhere is never changed.
11. **What it does not do:** it orders nothing and holds no merge.
    Whom the hub tells is the matter of [ADR-4979](4979-the-responsible-people-hear-once-of-a-red-branch.md).
    It reads no setting of a workgroup and no working mode.
    `store.episodes` is the read a later change starts from.
    Amended on 2027-01-01: [ADR-4983](4983-the-hub-orders-the-repair-of-a-red-branch.md) orders the repair of each cause, which this job only announces.

## Consequences

- The hub keeps no log of a run, so a broken runner that GitHub reports as `failure` reads as `code`.
- While the check of a list is red, a failure hidden inside a check that turns red with it shows only once the row is renewed.
- The list statuses do not prove the consistency tests of `platform tests`, because the lists are judged after a failed one as well.
  So a defect that showed beside posted list statuses stays open behind a red list, repaired or not, until the lists pass.
  Changed by [ADR-1998](1998-only-light-checks-run-automatically-on-a-push.md), amendment of 2027-01-02: these tests have two checks of their own, `platform consistency tests 1 of 2` and `platform consistency tests 2 of 2`.
  No list turns them red, so a cause they name is over when they pass; for `platform tests` the sentence holds for the guards it still runs.
- On `develop` the check `web checks and release build` works only in a run started by hand; in the run of a push it has nothing to do and passes.
  So a cause it named there ends at the next push without a proof that the defect is repaired, and an earlier pushed commit reads as free of it.
- When the script of a list crashes or GitHub does not take its status, a head whose static checks passed looks like one where they failed.
- Two defects that fail the same checks one after the other read as one cause, with the origin of the first.
- A defect that waits behind an open cause of its kind is not named until that one is over; the red checks of the head show it.
- The hub keeps the rows of the newest head alone.
  A row that failed later beside an open cause therefore names every pull request since the last commit on which the check of its list passed, once that cause is over.
  A row that expired and that a later pull request then enters as failed counts as the same row.
  A list the hub reads first on a later head counts its rows as having come with the cause, although a commit in between may have brought one of them.
  The first head says only that the check of the list failed, so nothing stored tells the rows apart; the cause names every pull request since the last good commit instead.
  Telling them apart would take the lists of every head, read from GitHub and kept: more reads and a further table for a case that needs a failed read of the list.
- The heads before this release have no recorded order, so a branch that is red at the first pass has no last good commit.
- A pushed head that merged several pull requests at once names only the one whose merge commit it is.
- No route changes `hub.core_branch_rule` yet; a repository with other check names needs a migration until there is one.
- A cause names at most 200 checks, rows and pull requests; it counts all rows, and the page says so where some have no name.

## Alternatives

- **A setting in the code**: refused, a rule about a repository is a setting in the database.
- **Asking GitHub for the history of a branch**: refused, only the synchronizer reads GitHub ([E-93](../KONZEPT.md#e-93)).
- **Judging at the request**: refused, a page shows stored results ([E-101](../KONZEPT.md#e-101)).
- **The sweep as the way of a verdict to the page**: refused, an event reaches the page within a second ([E-105](../KONZEPT.md#e-105)).
