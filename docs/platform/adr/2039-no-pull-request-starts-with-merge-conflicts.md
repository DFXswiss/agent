# ADR-2039: No branch and no pull request starts with merge conflicts

Status: Accepted (2026-12-22), behind the switch `conflict_free_start` (`src/agent_hub/features.json`).
Builds on [ADR-084](084-fix-conflicts-by-merge-commit.md) section 4 (the merge without the git binary), ADR-497 and ADR-608 (the conflict watch of open pull requests) and [ADR-820](820-a-device-decides-nothing.md).

- [KONZEPT](../KONZEPT.md): [E-76](../KONZEPT.md#e-76), [E-87](../KONZEPT.md#e-87), [E-88](../KONZEPT.md#e-88), [E-93](../KONZEPT.md#e-93)
- Deviates from DESIGN.md: no
- Summary: `github.create_pull_request` opens a pull request only when its head merges into the current head of the given base without conflicts, and `github.create_branch` creates a branch only from a starting point that merges into the current head of the working branch without conflicts.
  Conflicting files refuse the operation with `head_conflicts_with_base`, a merge that cannot be told with `mergeability_unknown`; nothing is created in either case.

## Context

On 2026-12-22 a session created the branch `pulls-age-filter` from `pulls-every-open-pr`, the branch of the open pull request #2021, which already conflicted with `develop`.
Its pull request #2038 into `develop` had all those conflicts from its first minute, with an empty start commit as its only own change.
The owner ordered that this can never happen again.

CONTRIBUTING.md already says "Branch from develop"; that rule did not prevent it.
At the time of the incident the platform told conflicts of pull requests that existed (`agent_runner.github.watch`, `agent_runner.github.keeper`, the hub's state of the core pull requests), but nothing checked a branch or a pull request when it was created.

## Decision

1. **The check.**
   The executor of `github.create_pull_request` merges the head with the current head of the given base before its `POST`.
   The executor of `github.create_branch` merges the resolved starting point with the current head of the repository's working branch before it writes the ref: `develop` where the repository has it, else its default branch.
   Conflicting files refuse the operation with the operation error code `head_conflicts_with_base` (not retryable); its message names up to 20 conflicting files, how many more, and the way out.
   Nothing is created.
2. **The merge is the platform's existing one.**
   It is the merge `github.merge_base` computes, as the conflict watch did until ADR-1316 P9a: the merge base from GitHub's compare, the trees of merge base, base tip and head (`merge_base.tree_files`), `merge3.merge_entries` and the line merge of every file both sides changed (`merge_base.resolve`), reading only the contents of those files (`merge_base.fill`).
   A head contained in the base tip, or a base tip contained in the head, merges without conflicts and needs no further read; a branch created at the working branch's head needs no compare at all.
   GitHub's `mergeable` cannot serve, as it exists only for a pull request that is already open.
   A task that knows its base names it to `fill`, so a base archive the merge takes is recorded for the task's wipe ([ADR-776](776-a-closed-task-leaves-nothing-on-the-runner.md) section 3).
   **Which listed conflicts count** (decision of the task's main session, 2026-12-22): the platform's merge detects no renames, merges only UTF-8 text up to `merge3.TEXT_LIMIT` line by line and trusts only regions anchored by a unique non-blank line, so three kinds it lists are no verdict git would give, and `content` is not always one either.
   - A conflict of a kind the merge judges like git counts: `content` of overlapping or adjacent changes of the same lines, `mode`, `type`, and `protected` for a protected name's such text line conflict, link, submodule or file against a directory.
   - `protected` is no kind of its own: the merge names every conflict of a protected name (`AGENTS.md`, `.claude` and the others of `tarsafe`) so.
     A protected name deleted on one side and changed on the other (for example a rename of `AGENTS.md`) counts as `modify_delete`, and one changed on both sides whose versions are not all UTF-8 text up to `merge3.TEXT_LIMIT` counts as `binary` (`start_conflicts._reclassified`).
   - A conflict of a kind it cannot judge like git counts neither as a conflict nor as clean: `modify_delete` (a deletion against a change may be a rename git merges cleanly) and `binary` (also a text over `merge3.TEXT_LIMIT` or one that is not UTF-8, which git may merge line by line).
   - `ambiguous` counts neither as well: a text line conflict, also of a protected name, that comes only from regions the line merge does not trust - lines matched only through blank or repeated lines, or a merge that differs by direction - where `git merge-file` may merge cleanly (two changes one blank line or one closing brace apart).
     `merge3.untrusted_only` tells it as information only; `github.merge_base` and every other caller of the line merge decide as before.
   - When every listed conflict is of the second kind, the operation ends in `mergeability_unknown`, not retryable, naming those files after the way out of section 4 (a); nothing is created.
   - When at least one listed conflict is of the first kind, the operation is refused with `head_conflicts_with_base`, and the files of the second kind are named with their kind.
3. **The way out** is in the message.
   For a pull request: create a new branch from the current base and carry the own change over.
   Stack only as section 5a says: when the work is impossible without another pull request's unmerged code and that pull request is free of conflicts (`mergeable` freshly read true), branch from it, name it under `Depends on` and still open the pull request against the base branch.
   The message never orders a session to change another task's pull request.
   For a back-merge: a refused back-merge needs a person, whom the session asks with `human.question` (section 5).
   For a branch: when its pull request will target the working branch, create it from the working branch's current head instead; when it will target another base, ask a person with `human.question`; after `mergeability_unknown`, request it again later.
   Stack on the conflicting starting point only once its pull request is free of conflicts, as section 5a says.
   A branch for another base: `github.create_branch` checks against the working branch and does not know the base the branch's pull request will target, so a branch for another base (for example a fix into `main` whose head conflicts with `develop`) can be refused.
   Branching from the working branch would then carry everything of the working branch into that pull request, so the refusal sends the session to a person instead (decision of the task's main session, 2026-12-22; the same exception as the session rules of #2075).
   `github.merge_base` is no way out before a pull request exists, as it merges into a pull request.
4. **Unknown is neither clean nor a conflict.**
   A read GitHub did not answer (`unreachable`, a server error) ends the attempt with `mergeability_unknown`, retryable: a read of the base tip, of the head commit, of the working branch or of the merge itself (`start_conflicts.reading`).
   A ref GitHub answers missing (`404`) is no unknown state: a missing head or base of a pull request stays `not_found`, as GitHub's refusal of the `POST` would be, and a missing `develop` makes the default branch the working branch.
   The bounded retry is the operation pipeline's existing one, three more attempts after 2, 8 and 30 seconds, then the operation fails retryable; the device adds no retry policy of its own (ADR-820).
   Two departures from the order that asked for every unknown result to end retryable as `mergeability_unknown` (decision of the task's main session, 2026-12-22):
   - (a) A merge larger than the platform computes - more file contents than `merge_base.MAX_BLOB_READS`, a tree GitHub lists only truncated, or an archive of the base larger than the platform reads (`archives.ARCHIVE_LIMIT`) - is `mergeability_unknown`, not retryable: repeating the same computation gives the same answer.
     Archive content or entries over the platform's limits (`tarsafe.UnsafeArchive("size_exceeded")`) count as an archive larger than the platform reads.
     Any other archive the platform refuses as unsafe ends as `github.merge_base` ends it: `upstream_error` for an invalid archive, its own code for an invalid path, with a message; nothing is created.
     Its message names the way out: request it again later;
     for a pull request, start a new branch from the current head of the base, which needs no merge check, and carry the change over; for a branch, do so only when its pull request will target the working branch, else ask a person with `human.question` (section 3); or make the change smaller, or resolve the merge with the base locally and push it.
   - (b) A GitHub rate limit is not mapped to `mergeability_unknown`: it stays on the platform's own bounded quota hold, after which the platform retries the operation itself.
   In both, the result counts neither as clean nor as a conflict, and nothing is created.
   Nothing is created before the check answered.
5. **No base is exempt; the semantics are exact instead.**
   - The given base of a pull request is the one checked, never `develop` by default: a base that is another pull request's branch is technically checked against that branch and refused by no name, but no text recommends such a base (section 5a).
   - An open pull request of the same head and base is still answered as before (`existing`, or the session's own after a lost answer), without a check: the look for it comes first.
   - A release pull request `develop` -> `staging` or `staging` -> `main` is opened by the release automation, not by the platform's operations, and CONTRIBUTING forbids a session to open one; if one is opened through the platform it is checked like any other, and a release head that conflicts with its base is a conflict to resolve before the release.
   - A back-merge in this repository is a pull request with head `main` (or `staging`) and base `develop` (ADR-957, ADR-902, `.github/workflows/ci-after-review-1.yml`).
     Opened through the platform it is checked like any other pull request, with no exemption by name (decision of the task's main session, 2026-12-22): a clean back-merge passes, a conflicting one is refused with its files.
     A conflicting back-merge needs a person (decision of the task's main session, 2026-12-22): the platform's session operations cannot carry out its resolution, as `github.merge_base` merges only a pull request's own base into its branch.
     The refusal says so and tells the session to ask with `human.question`; the person merges the release branch into a branch from the current working branch outside the platform's session operations, or resolves it otherwise.
     Such a conflict-resolution branch, once a person made it, passes: its pull request into `develop` opens, also after `develop` moved on without touching the resolved files.
   - A starting point other than the working branch that merges into it without conflicts stays allowed: another branch, another commit, a commit behind the working branch.
   - A starting point without a common history with the working branch (an orphan branch such as `gh-pages`) is no work on the working branch and stays allowed; GitHub itself refuses a pull request between unrelated histories.
   - A head in the identity's fork (HOT-33) is read in the fork and compared as `<fork owner>:<branch>`, as GitHub compares across a fork network; the base and the merge base are read in the repository.
   - A repository without `develop` is checked against its default branch.
   - **Section 5a, stacked work** (decision of the task's main session, 2026-12-22).
     A new branch starts from the freshly fetched head of the base branch its pull request will target, as a rule the repository's working branch, never from an older commit and as a rule never from another pull request's branch.
     The same page or the same files are no reason to stack.
     The only exception: the work is impossible without that pull request's unmerged code, and that pull request is free of conflicts at that moment (`mergeable` freshly read true); it is then named under `Depends on`.
     The stacked pull request still targets the base branch, the working branch, never the other pull request's branch.
     Reason: the lower pull request must be free of conflicts, and the check of the stacked pull request against the base branch then proves that the lower one's code it carries merges as well; a stacked pull request into the other branch would prove nothing about the base branch.
     Every text of the platform (the refusals, the specifications) names only the base branch as the target.
     The session rules state the rule where a session plans its branch in a pull request of their own, since they reach every session at once, whatever the switch says; this pull request does not change them.
6. **Not covered.**
   A pull request opened with `gh pr create`, on GitHub's web page or by a local agent outside the platform's operations, and a branch a local agent pushes with git, pass none of these executors.
   The conflict watch still tells a conflict of such a pull request once it is linked to a task.
   A branch that `github.push` creates - a commit to a new branch name, pushed (`push.py`, with the parent `commit._parent` takes from the session's checkout) - passes no start check either: a declared gap (decision of the task's main session, 2026-12-22), as a check in `github.push` would widen the owner's E-93 exception (section 7).
   `github.create_pull_request` still refuses its pull request before one exists, which is the net.
   Conflicts that only rename detection shows - a rename against a rename of the same file, a rename against an added file - are not seen, as the platform's merge detects no renames (`merge3`), as in `github.merge_base`; a declared gap (decision of the task's main session, 2026-12-22).
   A line conflict the platform's merge lists as `content` although `git merge-file` would merge it is still possible where an alignment over untrusted regions conflicts as well; GitHub's own `mergeable` of the opened pull request is the later net for it too.
   The other direction is declared as well (decision of the task's main session, 2026-12-22): the line merge can call a file clean that `git merge-file` conflicts on, from an ambiguous alignment of repeated lines (ancestor `a, return, a`, head `a, return`, base `a, a, return`); rare, and the platform computes nothing more for it.
   The check then lets such a start through, and GitHub's own `mergeable` of the opened pull request, which the session rules require to read right after opening and after every push, is the net (`test_merge3.test_a_known_case_the_line_merge_calls_clean_and_git_does_not`).
   GitHub's own `mergeable` of the opened pull request and the conflict watch remain the later net for them.
7. **Where it runs.**
   The check runs in the operation's execution, in the runner's executors of the two types, with its outcome in the operation's result or error.
   It is no hub request path: every Agent API endpoint and every statement stays within 100 ms ([E-87](../KONZEPT.md#e-87)), and a merge of three trees with GitHub reads takes seconds.
   It watches no pull request and tells nobody: it is a precondition of the one write the session asked for, made with the same identity.
   It decides nothing of its own ([E-76](../KONZEPT.md#e-76)): the hub orders it through the device state, the rule is fixed, and the retries are the pipeline's.
   **Its reads of GitHub are allowed only by the owner's exception to [E-93](../KONZEPT.md#e-93)** ("Ausnahme des Auftraggebers (2026-12-22)" there; the owner chose option C on 2026-12-22 after being asked with the options and their consequences: the exception now, the redesign later).
   E-93 lets only the central synchronization read GitHub, and E-93 point 9 lets only the owner decide an exception; this record claims no permission of its own.
   The exception is limited to the reads this check needs, as [05-runner.md](../spec/05-runner.md) names them:
   the head of the working branch (and the repository read for its default branch, only when the order reaches the default branch), the heads of the branches involved, the compare, the commits and trees of merge base, base tip and head, the contents of the files both sides changed (blobs or the base's archive),
   and, only on a repeated `github.create_branch` before its check, the head of the new branch (in the identity's fork when the operation goes there, the fork looked up read only when the pre-check found none).
   It holds only in `github.create_branch` and `github.create_pull_request` while the switch `conflict_free_start` is on, and it covers no other read.
   It is temporary: the central synchronization replaces these reads together with the implementation of E-93 ([ADR-2032](2032-webhook-deliveries-replace-github-reads.md)).
   Until then it stands as a known, owner-approved deviation under [Offene Abweichungen](../KONZEPT.md#d-offen) (row "E-93 Nur die zentrale Synchronisierung liest GitHub").
8. **The switch.**
   The behaviour is behind the feature switch `conflict_free_start`: while it is on, the hub names the order `conflict_free_start` in the device state (`agent_hub.sessions.conflict_start`), and the runner takes it with every device state (`start_conflicts.take`).
   The order carries the working branches a new branch is checked against, `{"working_branches": ["develop", ":default"]}` from the hub's one constant `WORKING_BRANCHES`, `:default` the repository's default branch as the named last resort ([E-76](../KONZEPT.md#e-76)).
   The runner takes the first of them that exists and adds no name, no order and no fallback of its own; when none exists, the operation fails `not_found`.
   Off, and towards a runner of an older release or a device state of an older hub, both executors write as before.
   The runner version rises by one raise file with the kind `rule`, `runner_raises/ADR-2039.json` in `agent_hub` and `agent_runner` ([ADR-1299](1299-no-work-for-a-device-below-the-minimum-runner-version.md), amendment of 2026-12-22), which counts it on from the frozen raises; the hub's minimum does not rise ([ADR-1932](1932-the-minimum-runner-version-rises-for-vm-operation-only.md)).
9. **Older guests** know neither code: a guest without the contract change `ADR-2039` reads `head_conflicts_with_base` as `conflicts_unresolved` and `mergeability_unknown` as `upstream_error`, each with its message (`guest_features.STARTS`).

## Consequences

- A session that branches from a conflicting branch learns it before any work, with the files named.
- Each refused or checked creation costs a few GitHub reads more: the working branch's head, one compare and, only when the two sides diverged, three tree listings and the contents of the files both sides changed; they are the reads the owner's temporary exception to E-93 covers (section 7), and the central synchronization of ADR-2032 replaces them.
- The tests replay the incident against the GitHub double and cover every point of section 5 and the unknown state, also of an unanswered tip read (`tests/platform/runner/github/test_start_conflicts.py`).
  Section 5a there: a branch stacked on a conflict-free pull request's branch whose pull request into the base branch passes, and one stacked on a conflicting pull request's branch that is refused (the incident).
  Section 5 there: the technical check against a given base that is another branch, the adoption of an open pull request, a clean release pull request.
  Also a clean and a conflicting back-merge (which needs a person), the conflict-resolution branch a person made, a clean starting point other than the working branch and a commit behind it, an orphan branch, a fork's head and a repository without `develop`.
  Section 2 there: a rename against a change is `mergeability_unknown`, a line conflict next to a binary one is refused, and a base archive the check takes is recorded for the task.
