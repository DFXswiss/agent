# ADR-3374: A new ignore of a test row names its repair task and lasts at most 3 days

Status: Accepted (2026-12-27), on the owner's decision of that day.
It amends [ADR-2777](2777-a-row-of-the-two-lists-can-be-ignored-until-a-time.md) points 2 and 5, [ADR-2778](2778-a-session-assigns-who-repairs-an-ignored-entry.md), [ADR-2784](2784-the-hub-reads-the-lists-of-test-runs-and-response-times.md) and [ADR-3245](3245-two-branches-never-conflict-in-a-result-list.md) points 4 and 5.
Amended by [ADR-5456](5456-the-hub-starts-the-task-that-repairs-an-ignored-row.md) (2027-01-02): the hub starts the task that `task.capture` assigned to the row.
It adds a field to the setting of [ADR-1153](1153-a-merge-never-waives-review-2-or-its-fixes.md#amendment-2026-12-26-when-the-hub-merges-is-a-setting).

- [KONZEPT](../KONZEPT.md): [E-54](../KONZEPT.md#e-54), [E-59](../KONZEPT.md#e-59), [E-67](../KONZEPT.md#e-67), [E-87](../KONZEPT.md#e-87), [E-93](../KONZEPT.md#e-93)
- Deviates from DESIGN.md: no
- Summary: In the list of the test runs of DFXswiss/agent, a new or extended `ignored_until` is valid only when it lies at most 3 days ahead and its entry names an open task that repairs the row.
  A row that is red only for an overrun of 100 ms names the overrun instead and may be ignored for 30 days.
  The script, the check `heavy test rows` and the hub refuse every other one.

(Numbered after its pull request, `adr/README.md`.)

## Context

- The goal is that every test run is green and none is ignored.
- A time could lie 30 days ahead, and nothing held a pull request back whose ignored row nobody repaired: the assignment of ADR-2778 was a second step that could be left out.
- The check of the rows, `heavy test rows` ([ADR-3478](3478-review-1-then-the-light-checks-then-the-heavy-runs.md)), runs on GitHub without access to the hub, so it cannot know whether a task exists or is open.

## Decision

1. **The rule.**
   For a row of `docs/platform/test-results.csv` with its entries, a new or extended `ignored_until` is valid only if
   - it lies at most 3 days ahead, and
   - its entry names the task that repairs the row; the task exists, is not closed, and is not the task that sets the entry, unless that task repairs the row itself.

   Where a pull request repairs the row, its task is the one to name.

   **An overrun needs no task.**
   A row whose last run is red only because a call, a statement or a commit took over 100 ms may be ignored for at most 30 days without a task.
   Its entry names the measured value and the statement or call instead.
   A run that is red for anything else as well falls under the rule above.
   What a session does stands in ["What a pull request tests and measures"](https://github.com/DFXswiss/agent/blob/develop/images/harness/topics/tests.md) alone.
2. **How the reason is named.**
   The first field of the entry's line holds the mark and, after a space, the task's ID, `<mark> <task ID>`, or the overrun, `<mark> 106.2 ms: <statement or call>`.
   Every reader passed over that field before, so an older branch and the hub that runs before this release read such a line as before.
   So the reason itself needs no table, column or migration.
   A later red run repeats the time of its row and names the same task again.
   A time given for an overrun counts for the run it was given for alone, because another failure would hide behind it.
   Once a newer red run is there, the row counts again, whether this branch entered that run, another branch did or the measuring run wrote it into the CSV file; it is ignored again with a reason of its own.
   That holds as well when the newer run repeats the time and no line of that time names a task (amendment of 2027-01-02, [#5619](https://github.com/DFXswiss/agent/pull/5619)).
   A later entry that names a task for the same run and time takes the time over for newer runs too, but only when it lies at most 3 days after that entry.
3. **What counts as new.**
   A time is new or extended when it lies ahead and is later than the row's time on the base branch.
   The check `heavy test rows` compares with the commit the branch left and with the tip of `develop`, the hub with its rows of the base branch.
   A time that comes from the base branch is none of the branch.
   For that check only a time in force on the base branch counts: one in a form no check reads, or over 30 days ahead, ignored nothing there, so any time in its place is new.
   One the base branch has for an overrun holds no newer run, so a new time of such a run is judged although it is earlier.
   That check reads the reason in the entries of the base branch.
   It holds that run only while the row still names an overrun: a task or no reason in its place is judged as new, because nothing would end the time with the next run any more.
   The hub's rows hold no reason, so it judges every time of a newer run that names one, also the time the base branch has.
   Of two runs ignored until the same time it judges the reason of the one that counts, and a task of the other one only when that one names none.
   A task that takes the place of an overrun for the same run is judged by both: `heavy test rows` judges its time and form, the hub whether it is open and may be named.
   The hub cannot see what the base branch says, so it judges every task an entry of the pull request names for the run that counts with a time at most 3 days ahead.
   A row whose run and time come from the base branch alone is none of the pull request, whatever its entries name for an older run.
4. **The script refuses first.**
   `scripts/last_test_results.py --ignore "<run>" <time> <task ID>` takes no time over 3 days ahead, none without a task ID, and none for a list without a folder of entries, because a line of the CSV file can name no task.
   With `"106.2 ms: <statement or call>"` in place of the task ID it takes a time up to 30 days ahead, but only for a value over 100 ms and a row whose last run is red.
5. **The check of the rows refuses the form.**
   The comparison of `scripts/due_tests.py check`, on a pull request the commit status `heavy test rows` (`scripts/list_checks.py --rows`, ADR-3478) and no light check, fails for a new or extended time that is too far ahead or names neither a task ID nor the overrun of a red row, in any row, also in the CSV file.
   Whether the run is red for the overrun alone no check can see, because a row says only that its run failed; the review compares the reason with the run (`REVIEW.md`).
   A commit that changes only CSV files keeps the reviews of the head before it, so no review reads an overrun that such a commit names: only the entry and the pull request's text show it.
6. **The hub refuses the task.**
   The build of a pull request's merge facts reads the entries the pull request changes and judges the time again and the task by the hub's own tables (`agent_hub.automerge.ignores`).
   - A task is one that sets the entry when it opened the pull request, stands in its title or is responsible for it.
     It repairs the row itself when `task.capture` assigned the row to it or to this pull request (`hub.entry_repair`).
     Of any other task the hub checks only that it is open, not that it repairs this row.
   - A refusal counts as a failed check of the head, also while `heavy test rows` is not green: nothing merges it, no heavy run is ordered for it, and the coordinator gives it back to its session.
     It is no light check: the light checks are judged without it, and their start after a clean Review 1 goes out as for any other head ([ADR-3478](3478-review-1-then-the-light-checks-then-the-heavy-runs.md), points 1 and 9).
   - The hub says so at once (amended on 2026-12-28, #3780 and #3801).
     The entry `agent/light-checks` on the pull request names the first row, its reason and how many more there are, in every state ([ADR-2915](2915-the-state-of-the-light-checks-on-the-pull-page.md)).
     The task gets a notice as soon as its session's turn has ended ([ADR-1517](1517-no-open-pull-request-without-a-working-session.md), section 9).
     It names at most ten rows with their reasons, the number of the rest, and the repair.
     A task in the working mode `coordinator` gets the same text with its job `fix_checks` instead ([ADR-1417](1417-coordinator-mode-the-pull-request-process-on-the-hub.md)).
     A row refused only later, or then for another reason, is told as quickly: with a further notice, or a further job.
     Before, the entry said that the start is due, and the session waited for a merge the hub refused.
     The merge conditions name each row with its reason: `ignore_unnamed`, `ignore_too_far`, `ignore_task_closed` or `ignore_own_task`.
   - An entry the hub could not read (`ignore_unread`) holds the head until a build reads it.
   - The hub keeps the row's name and the reason with the facts, and nothing else of the file.
   - The reads run in the background with the build, never in a request of the Agent API.
7. **Existing times stay.**
   A time from before this decision stays valid until it comes, at most 30 days ahead as before.
   It can be extended only under this rule.
8. **Only the test runs.**
   The list of the response times keeps its 30 days and names no task.
9. **Where the hub asks for it is a setting.**
   The merge rule of a repository and a target branch (`hub.core_merge_rule`, ADR-1153) has the field `repair_ignores`; the hub judges only pull requests whose rule has it on.
   - The migration `20261227201500_merge_rule_ignores` turns it on for `develop` of DFXswiss/agent, and it is off everywhere else.
   - An admin changes it on the page "When the hub merges" or with `agent-platform repo merge-rule set --repair-ignores on|off`, and each change is the audit row `org.merge_rule`.
   - A change counts with the next build of a pull request's facts, which a push to it or to its base starts.
   - `staging` takes no rule, and the hub refuses the field for `main`: a release carries the times `develop` took, and its gate reads them as before.
   - The script and the check of points 4 and 5 are this repository's own files and hold in it alone.
10. **An entry with a long line is tidied later.**
    With its reason a line may exceed the 128 bytes of ADR-3245 point 4, so its entry is removed only once every time in it has come and no row needs it.
    No new line names a task for such an old time, so git takes no new entry for the removed one renamed.
    A longer line with an overrun stays: the same statement may be named again, and two branches that removed the old entry and added a similar one each would conflict.

## Consequences

- A session that meets a foreign red run assigns the repair first and ignores the row then.
- When a repair takes longer than 3 days, the time is set again in a visible change, with a task that is still open.
- When the named task closes before the merge, the next build of the facts refuses the pull request; the facts are built again after about 5 minutes.
  A merge in between can still pass.
- A branch that enters a newer red run repeats the time and the task of `develop`; when that task is closed by then, or is the branch's own without the assignment, the hub refuses the row until it names another one.
- After the merge nothing takes the time back when the task closes: it ends by itself within 3 days.
- An overrun can stay unrepaired for 30 days, and nobody is assigned to it.
- The page of ignored tests and measurements reads nothing new.
  Who repairs an entry still comes from `hub.entry_repair`; the task in the entry's line is in none of the hub's tables.

## Alternatives considered

- **The repository and the branch as constants of the hub**: a rule about a repository or a branch is a setting (`CONTRIBUTING.md`).
- **Every base that has a merge rule**: such a rule exists for another repository as well, whose lists this decision does not change.
- **A column of its own in the entry**: the hub that runs reads the entries of `develop` and refuses a line with another number of fields, so the lists would stand still until the release.
- **The task in `ignored_until`**: every older reader calls such a text an unreadable time.
- **Only `hub.entry_repair`, without a name in the entry**: the check of the rows could not see that a repair is missing, and the change itself would not show who repairs the row.
- **A question of that check to the hub**: it needs a credential in a check that runs the code of a pull request.
- **A commit status of its own for the hub's judgement**: it is one more write to GitHub for each head, and the merge conditions already show the reason.
