# Pull request lifecycle

This document is the **canonical** central rule for when a draft pull request is published, what may wait until after publication, and what Ready for review / completion still requires.
Its rules on the draft, the checks, Ready and who merges are part of the [A38 method](a38.md), which links them; tool plugins and other repositories refer to that entry point and do not redefine them.
What it says on when work is done is no part of A38.

Session-specific review waivers are not a global default.

## Status terms (canonical)

Use these terms only.
Do not call an earlier stage finished, done, or completed.

- Term: **Draft**
  - Meaning: Open GitHub pull request with `isDraft=true`.
    Never finished, done, or completed — even when tests pass.
- Term: **Ready for review**
  - Meaning: Leave-draft transition (`gh pr ready` / `isDraft=false`) after the required checks on the exact clean signed final head and a review that is still valid for that head.
    Still not merged and still not completed.
- Term: **Merged / completed**
  - Meaning: Only after a **verified merge**: the hub's merge of a finished pull request, or a person's merge of what stays with a person ([Merge / completion](#merge--completion), ADR-695).
    Ledger `task-done`, checklist closes, spine states, and Ready for review are **not** proof of pull-request completion.

A draft plus local tests is still **not** Ready for review and **not** completed.

The **final head** (also "final state") is the head of the finished change: its planned commits are made and the review findings are fixed.
A moved target branch never changes that and is never a reason to wait, to pause, to defer tests or reviews, or to leave work unfinished ([CONTRIBUTING.md](../CONTRIBUTING.md), [ADR-497](platform/adr/497-a-moved-target-branch-is-never-a-reason-to-wait.md)).

## Draft publication

A task that will change a repository opens its draft pull request **before any code is written**.
Its first step is: create the feature branch from the base, create **one signed initial commit** (an empty commit is allowed), **push** it, and **open a draft pull request**.
Only then does the task write files in that checkout.
The feature branch starts from the freshly fetched head of the base branch the pull request will target, as a rule the repository's working branch (for example `develop`, or the default branch where there is none), never from an older commit and as a rule never from another pull request's branch.
The same page or the same files are no reason to stack.
Stacking is allowed only when the work is impossible without another open pull request's unmerged code and that pull request is free of conflicts at that moment (`mergeable` freshly read true); the stacked pull request still targets the base branch, never the other pull request's branch.
When that pull request has a conflict, or its `mergeable` stays unknown after reading it again, the work does not stack: whatever part needs none of its code is done from the base branch, and for the rest the work names which pull request must be free of conflicts or merged first, or a person is asked.
The stacked pull request's text names the lower pull request under `Depends on`, which commits belong to it, and the merge order `after <repo>#<n>`.
It stays a draft, without a review comment, Ready or merge, until the lower pull request is merged and the upper branch is brought over; then the lower one is dropped from `Depends on`.
Its own change is written and pushed as usual; once only its closing process is left, the work on it stops with a note that the pull request waits for `<repo>#<n>`, and resumes once the lower one is merged.
After the lower pull request's (squash) merge the upper branch is brought over by merging the base branch into it with a signed merge commit (on agent.dfx.swiss `github.merge_base`), never by a rebase; in each conflict the base side wins for the lower pull request's content, and the diff against the base must then show only the pull request's own change.
`mergeable` is read right after the draft is opened and after every push; only `true` passes, and a conflict is resolved before further work.
A task that only reads or researches opens no pull request, except in `DFXswiss/agent` when it looks for the cause of a red test run: there the draft comes first ([a38.md](a38.md#draft-and-lifecycle)).
That initial commit is the task's **first signed task commit**: where another document says the draft is published immediately after the first signed task commit (for example `AGENTS.md` and the agent-base line of `CONTRIBUTING.md`), it means this initial commit, made before any code.

Waiting for the first commit is not enough: sessions that committed late wrote code for 30 to 60 minutes without a pull request (observed 2026-12-02), so the draft comes first.
When a task nevertheless already holds a signed task commit, or has already written files, without a draft, it pushes and opens the draft immediately.

Where the draft is opened:

- **Task sessions of agent.dfx.swiss** follow the session rules (`images/harness/RULES.md`, section "A task that changes a repository"): `github.create_branch`, `github.commit` with `allow_empty: true`, `github.push`, `github.create_pull_request` with `draft: true`.
  The platform enforces it (contracts/changes/DRAFT-PR.md): the first time a main session writes a file in a repository checkout (also with `workvm_sync` from the work VM), or requests a `github.commit` that changes files and is not refused (also one still pending), while no pull request of its task is known to the session for that repository, it gets the instruction to open the draft at once.
  A subagent is not told: it works for its main session, which opens the task's draft; the subagent's first change still counts for the mark.
  Ten minutes after the task's first change (`agent_hub.sessions.rows.NO_PR_AFTER`) the open task is marked "no PR" in the task list while it has no linked pull request of its own that is open or merged.
  Reading, research, the empty initial commit and refused, denied or failed operations never trigger it.
- **The legacy executor flow** opens it with `pr.open`, then `agent github pending` or the equivalent knock-driven scan.
- **The script-owned coordinator** creates the signed empty commit, pushes it and opens the draft before the first implementation lane for orders and for issue workers with `"draft_on_accept": true` (DESIGN.md §19, [issue-coordinator.md](issue-coordinator.md)).
  An issue worker without it keeps its documented behavior: its first commit is the implementation lane's output, published as a draft at once.
  Workers that change repositories should set `draft_on_accept`.

- Reuse a matching open pull request for the same session, repository, and base; do not open a second one.
- Do **not** wait for full local test suites, A38 author reports, live joins, or independent reviews before that first draft publication.
- Before publication, perform only the **basic** secret, scope, and signature checks needed to publish safely.
  Those are not full test gates.
- An explicit stop, or missing permission to publish, **blocks** draft publication and must be reported promptly.
  Do not invent a substitute path.

The signed initial commit may be empty for every task; it carries no claim
about tests or reviews.

Early draft publication does **not** mark spine checklist keys such as `local_check_pass` or `pushed` as passed, and it does not claim tests, A38 evidence, or reviews are complete.
`agent allow --action pr-create` already permits draft creation; no separate runtime switch is required for this rule.

The spine checklist key `pushed` remains **final validated push bookkeeping** after the applicable measured checks for that workflow step.
Early draft publication via `pr.open` is allowed independently of that checklist close.

## After the draft exists

Work continues on the same draft.
Proposal measurement for A38 migrations or bootstrap may follow publication; it is not a precondition for opening the draft.

**The process of DFXswiss/agent.**
Its reviews are records and not comments, so the hub starts the light checks of a head itself once it stored a Review 1 record of exactly that head without a merge blocker, on a draft as well ([Review records](a38.md#review-records), "CI").
No review comment, no label `ci` and no gate starts them, and nobody sets that label for it.
Ready and the merge then follow [the reviews they need](a38.md#which-reviews-ready-and-a-merge-need), green light checks and a green `heavy test rows` ([ADR-3478](platform/adr/3478-review-1-then-the-light-checks-then-the-heavy-runs.md) point 9).
What this section says of a review comment, the gate `ci after review 1`, the label `ci` and the guard is the process of a repository whose reviews are comments.

What a pull request tests and measures says [`images/harness/RULES.md`](https://github.com/DFXswiss/agent/blob/develop/images/harness/RULES.md#what-a-pull-request-tests-and-measures).
CI follows [ADR-902](platform/adr/902-no-ci-before-review-1.md), "No CI before Review 1" (GitHub Actions and the platform checks of agent.dfx.swiss), in every repository: on a pull request no run that takes a runner starts before a Review 1 of its current head exists, as a record or as a comment; the label `ci` does not lift that gate, and a new commit voids it.
That holds for a task in the working mode `coordinator` as well ([ADR-1478](platform/adr/1478-coordinator-light-checks-on-push.md) as amended on 2026-12-24).
The start on push ADR-1478 built for that mode is no exception any more; its code runs only while the switch `coordinator_light_on_push` (`src/agent_hub/features.json`) is on.
Only the light checks start automatically.
A heavy test run of a pull request starts only when every light check of its current head is green ([ADR-3478](platform/adr/3478-review-1-then-the-light-checks-then-the-heavy-runs.md)); [the order of the runs](https://github.com/DFXswiss/agent/blob/develop/images/harness/topics/run-order.md) is the whole rule.
Where the reviews are comments, the gate `ci after review 1` requires the label `ci` on a draft, reuses matching dispatches for the exact branch and current head, and dispatches only the missing light checks.
A new feature branch commit cancels older runs subject to the exceptions in ADR-902.
A new head of `develop` cancels the light runs of its older heads in the same way.
No heavy check runs in the platform's CI, on no head and on no order ([ADR-4552](platform/adr/4552-no-heavy-check-runs-in-the-ci.md)); the CI only checks the rows of the heavy runs, which run outside it.
The newest head of `staging` is no exception: no push and no release gate starts a heavy suite there ([ADR-2559](platform/adr/2559-releases-need-fresh-results-of-the-heavy-tests.md)).
What the releases need instead says ["What a pull request tests and measures"](https://github.com/DFXswiss/agent/blob/develop/images/harness/RULES.md#what-a-pull-request-tests-and-measures); how this repository starts and checks it stands in [CONTRIBUTING.md](../CONTRIBUTING.md).
Where the reviews are comments, the label `ci` is set only once Review 1 of the head ended without a defect, right before its comment, and never earlier ([the order of the runs](https://github.com/DFXswiss/agent/blob/develop/images/harness/topics/run-order.md)).
On a draft, a person sets the label `ci` first, then the Review 1 comment is posted.
If the label comes after the comment, GitHub starts nothing by itself: the platform starts the gate once per pull request and head - when it adds `ci` itself, and through its CI controller when it finds `ci` on a draft whose current head has a Review 1 comment the A38 guard counts, whoever set the label (ADR-1145).
The Review 1 comment is never posted again for this: the platform refuses a second review comment of the same kind for the same head with the same result (`review_duplicate`, ADR-1145).
The CI controller polls, so for the checks of `.agent/ci.json` either order works.
A repository without the gate (its A38 guard and `ci-after-review-1.yml` retired, hub-only merge) names its light workflows in its trusted default branch's `.github/pr-guard.json` as `lifecycle.light_workflows` ([ADR-902](platform/adr/902-no-ci-before-review-1.md), addendum of 2026-12-18).
The CI controller then dispatches them itself under the gate's rule: the defect-free Review 1 comment of the current head that the A38 guard counts, no draft or a draft with `ci`, a pull request of the repository itself into `develop` from a branch that is not `develop`, `staging` or `main`, once per pull request and head.
It dispatches only a workflow whose file at the head declares the input `head`, with exactly the inputs it declares among `pr`, `head` and `base`.
A repository without that key keeps its gate.
Before a defect-free Review 1 comment names the current head, only a person sets the label `ci`: the platform refuses every operation of an agent, task, subagent or bot that would add `ci` (any case, with surrounding whitespace) to a pull request before then, and to an issue at all (`label_forbidden`, ADR-983); removing `ci` is always allowed.
The one exception is the platform's own Review 1: when it posts a defect-free Review 1 comment the A38 guard counts on a draft without `ci`, it sets `ci` right before the comment, so the gate finds the label (ADR-1145).
So an agent sets `ci` on a draft only after that comment, and the platform then dispatches the gate for the head (ADR-1145).
Once the light checks of the head passed, the guard marks the draft ready, and leaving draft starts nothing.
The hub's Ready step of auto-merge comes earlier ([ADR-695](platform/adr/695-auto-merge-per-task-and-pull-request.md), owner decision of 2026-12-14).
It marks a draft ready whose head is in a class of auto-merge (ADR-1276), with [the reviews Ready needs](a38.md#which-reviews-ready-and-a-merge-need) clean on its head and no red check, and the hub merges it only once its light checks passed.
In DFXswiss/agent that Ready follows the light checks, since it also needs their green `heavy test rows` ([ADR-3478](platform/adr/3478-review-1-then-the-light-checks-then-the-heavy-runs.md) point 9); elsewhere the light checks can start with it.
While the hub merges by itself, an admin's draft needs no class for that, and no other draft leaves draft by the hub's own decision ([The hub merges by itself](#the-hub-merges-by-itself)).
Otherwise a draft whose head is in no class waits `not_eligible`: the authoring session marks it ready itself once those reviews name its head ([ADR-1905](platform/adr/1905-an-authorized-agent-marks-ready-and-asks-the-hub-to-merge.md)), its light checks start as above, and it asks the hub to merge it (`github.merge`) when its instructions ask for the merge.
A draft-only, no-merge or Ready-only order asks for no merge.
A person's draft hold keeps the pull request draft.
The write hold below can keep a pull request Ready without a green light run, so a pull request without a green run of its light checks on its head is not merged.
The bot-opened release pull requests keep their light checks without a Review 1 comment, and the head a measuring run wrote gets them from the hub without a review ([ADR-2852](platform/adr/2852-the-hub-measures-develop-every-night.md) point 17).
A pull request no task leads is the other exception: nobody orders its review, so the hub starts the light checks of its head without one ([ADR-1921, amendment of 2026-12-27](platform/adr/1921-the-develop-merge-gate-requires-the-release-gates-light-jobs.md#amendment-of-2026-12-27-red-light-checks-show-before-staging)).
[Full suite after Review 1](a38.md#full-suite-after-review-1) defines what counts as a full suite and how the guard and the platform enforce it; its exceptions include the platform's CI checks of a release rule's release pull request (for example `develop` → `main` from the repository's own branch), which are not held.

The touched heavy test runs, A38 author evidence unless a report waiver applies (write collaborator, independently confirmed markdown-only, independently confirmed guard-docs, or a public target whose trusted `.github/pr-guard.json` sets `public_ci_on_github`), current-base policy checks, and the live join remain required for **Ready for review** on the exact clean signed final head.
Markdown-only and independently confirmed guard-docs waive the local suite and author report; they do not hold Ready through red CI.
The public-repository waiver does the same: the repository's GitHub checks are the evidence and stay required.
A bytes change of `.github/workflows/a38-guard.yml` in an independently confirmed guard-docs change set, like any other workflow path, still needs maintainer policy approval on the current head.
Independently required GitHub checks and repository review gates also remain required unless a separately granted deviation says otherwise.
Do not encode a one-off session waiver as the standing rule.
Completion still requires the merge: the hub's merge of a finished pull request, or a person's merge of what stays with a person ([Merge / completion](#merge--completion)).

## CI while the draft is open

Hosted CI and other applicable checks may fail.
There is no promise that CI never fails.

**Red CI is a blocker owned by the author:**

- Inspect the **actual** failing logs for the current head.
- Fix the root cause.
- Rerun the **actual** affected checks on the current head.
- Do not hide, skip, or override failures.
- Do not claim green from local results alone when the required hosted check is red or missing.

Pending checks must be labeled **pending**.
Do not fabricate a pass.

On drafts without `hard_fail` that are not independently confirmed markdown-only and not independently confirmed guard-docs, the blocking `A38 / report (<target>)` commit status is omitted when none exists.
The guard does not post pending and does not invent a pass.
When the review completion is missing or invalid and a success is already on that context, it is replaced with failure whose description starts with `review_fail:`.
The failure posted while the pull request is still Ready, before it returns to draft, uses the same prefix.
Independently confirmed markdown-only drafts without `hard_fail` post enforce **success** (`pass: markdown-only change set; A38 report not required`) on that context when the review completion is valid.
Independently confirmed guard-docs drafts without `hard_fail` post enforce **success** (`pass: guard-docs change set; A38 report not required`) on that context when the review completion is valid.
A guard-docs draft that changes the bytes of `.github/workflows/a38-guard.yml` posts that success only after a maintainer approved the current head; until then it publishes no new status and gets the approval comment.
If the review completion is missing or invalid, those drafts omit a new blocking status when none exists, and a leftover success on that context is replaced with failure whose description starts with `review_fail:`.
Other drafts without `hard_fail` follow that same rule: omit only when no status exists, and replace a leftover success with failure whose description starts with `review_fail:` when the review completion is missing or invalid.
On `hard_fail` the guard posts `failure` on that context against the PR head even while draft, so the Checks box is red.
A leftover `failure` whose description starts with `hard_fail:` is success-cleared on the next draft reconcile that is no longer `hard_fail` and whose review completion is valid; that is not a test-pass claim.
A leftover `review_fail:` is success-cleared the same way.
A missing or invalid review completion leaves that `hard_fail:` failure in place.
An ordinary `fail:` leftover is left unchanged.
Other enforce failures on the same head stay.
Neither the omission nor the `review_fail:` replacement is a pass.
`observe` stays advisory and unchanged.
Configured `not_applicable` exclusions may still write success on that context only to clear a wrong prior status; that is not a test-pass claim.
Real red hosted CI remains a blocker.
Once the pull request is Ready for review, A38 publishes success for valid author-report evidence, or for an author-report waiver: the write-collaborator waiver (author is a GitHub `User` who currently has `write`/`maintain`/`admin` on the target, or the latest `User` `ready_for_review` actor does), independently confirmed markdown-only, independently confirmed guard-docs,
or the public-repository waiver (`public_ci_on_github` on a public target).
Those waivers cover only the author-report gate—not policy, workflow inventory, or migration failures.
Only the write-collaborator waiver holds Ready through red CI.
Only `User` actors can grant it; bots/apps and association strings cannot; timeline 401/403/404 yields no waiver without crashing assessment.

Ready for review does **not** start GitHub Actions.
Where the repository opts in to [bot-owned fork workflow approval](a38-guard.md#how-fork-github-actions-are-meant-to-work), the trusted guard approves held fork runs after the local report is accepted or an existing waiver applies and the review rule that Ready uses holds for this head (two review comments,
or one for an opener of [the guard's exception](a38.md#which-reviews-ready-and-a-merge-need)).
Ready still requires the review record, an accepted or waived local report, and green required CI.
That approval starts execution; it is not itself a green check.
The merger does not click **Approve and run workflows**.

Repositories can enable the [guard's continuous readiness reconciliation](a38-guard.md#optional-continuous-readiness).
Lifecycle Draft/Ready writes run only on A38-enforced targets; excluded bases (for example a develop→main release PR) are left untouched.
Exact target `main` is out of scope for A38 when it is not the repository default branch, not only when listed in `a38.exclude`.
A repository whose default branch is `main` may list `main` in `a38.enforce`.
An open Ready PR on an enforced target returns to Draft with an explanatory comment when required CI
is missing, queued, running, blocked or failed, GitHub confirms merge conflicts, the review completion is missing or invalid, the second review comment is missing (reason `second review comment missing`; not for an opener of [the guard's exception](a38.md#which-reviews-ready-and-a-merge-need)),
or second-run defects block the merge (`blocks_merge` true with `defects` >= 1, reason `Review defects block the merge`).
A stale first-run or second-run review on an ancestor head whose later changes are not all markdown fails with `review head <a> is not the current head <b>`.
A human draft hold is separate: the newest `convert_to_draft` timeline event by a GitHub `User` other than the guard, newer than the newest `User` `ready_for_review`, keeps a draft in draft and returns a Ready PR to draft.
A non-`User` ready event does not release it.
The hold ends when a person marks Ready after it or when the first-run review record selected for the current head names that head exactly (not an ancestor) and was created strictly after the hold event.
An unreadable timeline, or an unreadable timeline entry, is `draft hold unavailable`; a draft stays draft and a planned Ready mutation is blocked, but a Ready PR is not forced to draft.
When the newest draft/ready timeline event is `ready_for_review` while the PR is a draft, the state is `draft hold pending`: the timeline has not caught up, so the draft stays draft and a planned Ready mutation is blocked.
The visible comment names the actual blocker(s), not a canned "CI or merge conflicts" alternative.
The title line comes first, then the existing sentence.
Titles: `Back to draft` / `Zurück auf Entwurf`, `Ready despite blockers` / `Bereit trotz Hindernissen`, `Ready for review` / `Bereit zum Review`, `Ready held` / `Ready bleibt`, `Draft held` / `Entwurf bleibt`, `Checking readiness` / `Status wird geprüft`, `Readiness unchanged` / `Status unverändert`, `CI authorization` / `CI-Freigabe`, `CI runs cancelled` / `CI-Läufe abgebrochen`,
`CI succeeded` / `CI erfolgreich`, `CI finished with failures` / `CI mit Fehlern abgeschlossen`, `CI started manually` / `CI manuell gestartet`.
A write collaborator holds Ready through missing or red CI only (author is a GitHub `User` with write on a Ready PR, or the latest `User` `ready_for_review` actor — or the matching webhook sender, which only an external trusted event handler supplies; the installed guard reads the Ready actor from the timeline — has write).
In that hold, lifecycle leaves the PR Ready (`action: unchanged`) and still records the CI reasons for audit; it does not post a draft-intent comment or call the draft transition.
Confirmed merge conflicts, a missing or invalid review completion, a missing second review comment (reason `second review comment missing`; not for an opener of that exception),
and second-run defects that block the merge (`blocks_merge` true with `defects` >= 1, reason `Review defects block the merge`) always return Ready to Draft, including while that write hold would otherwise apply.
If a lagged timeline caused an auto-draft, the next reconcile still sees the Ready actor on draft and restores Ready only when GitHub `mergeable` is true, there are no conflicts, the review completion is valid, the second review comment is not missing (or the opener is one of that exception),
and that second-run block is clear, even when CI is red.
This restore does not require `auto_ready`.
No-write authors who mark Ready without a valid author report still fail A38 and are still auto-drafted unless the markdown-only, guard-docs, or public-repository waiver applies.
After the CI authorized by the bot succeeds, it can restore Ready only with
current A38 evidence and confirmed mergeability (including a write-collaborator enforce `pass` without a report: author or latest `User` Ready actor).
Required workflows, conditional
CI scope, control-workflow exclusions and the polling schedule belong to the
adopting repository.
This does not rerun tests, submit review approvals or merge.

If the repository's guard integration is known to be defective, require a **verified** rollout of the fixed integration before Ready for review.
Do not instruct merging through red statuses.

## Ready for review

Stay draft until Ready for review is earned for the current head.
Checks and the local CI report stay bound to that exact clean signed final head.
Which reviews Ready needs on agent.dfx.swiss is in [Which reviews Ready and a merge need](a38.md#which-reviews-ready-and-a-merge-need) alone.
What item 4 says of a second review comment is the rule of the guard, for a repository that runs it and whose reviews are comments.
The review follows item 4:

1. The runs and measurements [`images/harness/RULES.md`](https://github.com/DFXswiss/agent/blob/develop/images/harness/RULES.md#what-a-pull-request-tests-and-measures) asks for.
2. For A38 adopters: author report publication (unless waived because the author or the latest human Ready actor currently has write/maintain/admin on the target, **or** the change set is independently markdown-only **or** independently confirmed guard-docs, **or** the target is public and its trusted `.github/pr-guard.json` sets `public_ci_on_github`),
   current-base (or exact approved head) policy checks, and the live join required by [a38.md](a38.md) and [a38-guard.md](a38-guard.md).
3. Independently required GitHub checks on this head (`skipped` and `cancelled` are not green unless the workflow documents that skip).
   Independently confirmed README-only, markdown-only, or guard-docs file inventories (same fail-closed exceptions as [a38-guard.md](a38-guard.md)) also allow a completed required check to conclude `skipped` or `neutral`, and they accept a listed required check that is missing from the latest workflow suite (including nested E2E on another suite).
   A verified author A38 report on this head may treat a matching completed required check that concluded `skipped` or `neutral` as green; it does not waive a missing check.
   Guard-docs is an inventory waiver, not a posted-report authorization.
   `cancelled`, failed, and pending required checks still block.
   Inspect both the PR check rollup and the workflow-run inventory of the current head and the merge commit: `action_required` runs may be absent from the check rollup.
   A38 equivalence covers only the jobs in its active policy; it does not replace independently required security or other GitHub-only checks.
   Bot authorization to start a run is not a successful run.
   While workflow approval is enabled, a hold that is not required, not allowlisted, and never started a job does not block Ready and does not hide an older same-head result of that workflow.
   A hold that this reconcile approves is queued, and Ready waits until that run finishes when its SHA is the current head or the merge commit.
   An older commit of the branch is not part of that inventory.
   A run whose head repository is not this pull request's head repository is not either.
   A merge-commit run that does not name a head repository fails closed.
   When this pull request does not name its fork, a merge-commit run that names a repository is excluded.
   Ready reads check runs and commit statuses for the current head and for the merge commit when that SHA differs.
   A check that is not success on either SHA blocks.
   A success on one SHA does not hide a non-success of the same name on the other.
   The newest remaining run is judged by the existing rule: success is green, and failure, timeout, cancellation after a job started, and a run that is still going are not.
   Required workflows, allowlisted workflows, and the same hold while approval is disabled still block.
4. The [review completion](a38.md#review-completion) for this head: the author's comment inside the `<!-- A38-REVIEW:v1 -->` markers (a new payload is `a38-review/v2`; schema `a38-review/v1` stays readable as JSON, and the human lines in [Review completion](a38.md#review-completion) are still required) and no unresolved review thread the guard rejects.
   That comment contains exactly one full run, and that run is `conformity-a` with `logic-a`.
   `conformity-b` with `logic-b` is a later separate comment: the guard ignores it when choosing the review comment, but it can complete the review rule that held fork CI approval and Ready require.
   The guard's Ready requires this second comment, but for an opener of [its exception](a38.md#which-reviews-ready-and-a-merge-need).
   A newer second-run comment does not hide an older valid first-run comment.
   Choosing that comment ignores the second run.
   The newest well-formed second-run comment that covers this head still returns a ready pull request to draft when its JSON boolean `blocks_merge` is true and `defects` is an integer >= 1.
   The reason is `Review defects block the merge`.
   A write hold does not keep Ready.
   A newer well-formed second-run comment with `blocks_merge` false clears that.
   A comment that does not parse, whose declaration or human record is invalid (including a missing prompt or a missing record), whose visible sentence does not match `blocks_merge`, whose pass-run titles do not name one shared non-empty model, or whose `blocks_merge` is not that boolean paired with a counted `defects`,
   does not clear an older blocking comment and does not itself return the pull request to draft.
   While the switch `finding_classes` is on, as on agent.dfx.swiss, that block names the integer `merge_blockers`, equal to `defects`, and no `blocks_merge` key: read `blocks_merge` true as `merge_blockers` >= 1 and false as `merge_blockers` 0 ([Review completion](a38.md#review-completion), [ADR-2294](platform/adr/2294-three-classes-of-finding-and-the-merge-condition.md)).
   The guard does not judge that model name and does not keep a list of names.
   Two review comments are required before the guard's Ready.
   Absence of a well-formed second-run comment fails Ready with `second review comment missing`.
   A blocking second run fails with `Review defects block the merge` and does not also report the second comment as missing.
   A comment that is not a well-formed second-run signal leaves the second comment missing under that standard and does not clear an older blocking comment.
   For an opener of the guard's exception a missing second comment alone does not fail it.
   Posted before the first run, it still does not replace the first-run comment.
   If the only review comment is the second run, the result is `review completion comment missing`.
   The comment Ready reads is the first run.
   A pass run there that does not name one shared non-empty model in both titles is `review title model missing`.
   An `n_a` run names no model.
   A comment that contains both full runs is neither comment (reason `review runs must be separate comments`) and a newer both-runs comment does not displace an older valid first-run comment.
   The first-run comment comes first: a local CI report counts only when its run started after the oldest valid first-run comment that names exactly that head ([Full suite after Review 1](a38.md#full-suite-after-review-1)).
   The guard refuses a report whose run started before that comment (`local CI run started before the defect-free Review 1 comment of this head`) or that has no such comment (`local CI report needs the defect-free Review 1 comment of this head before its run`).
   The second-run comment comes after the first exists; it may be posted before or after the local CI report.
   A new head invalidates the local CI report.
   A review declaration stays valid when its head is the current head, or a commit after the pull request base that the current head still contains, every file changed between that commit and the current head ends with `.md`, and the comment was created after that named commit.
   The base commit itself, an older commit, an unrelated head, a diverged head, and an ancestor with a non-markdown change after it do not stay valid.
   The one other change a declaration stays valid over is screenshot baselines of a pinned adopter, approved by a visual review of exactly the current head ([Visual review of screenshot baselines](#visual-review-of-screenshot-baselines)).
   If the guard cannot read that ancestry or the change list, the declaration does not count.
   A compare file list that is missing, malformed, or 300 entries long (GitHub's cap without a truncation flag) fails closed; an empty readable list counts as no changed files.
   A stale first-run declaration fails with `review head <a> is not the current head <b>`, naming both short heads; the return-to-draft comment keeps that sentence.
   When the markdown-only relaxation is why the first-run or second-run record still counts, the Ready comment names both heads.
   An unreadable second-run ancestry fails Ready with `review ancestry unavailable` for every opener, including one listed in one_review_authors.
   It is not `second review comment missing`.
   A stale second run does not set or clear a signal.
   If no second run covers the head, unreadable ancestry is reported first, then the stale reason naming both heads, then `second review comment missing`; a one-review opener does not fail for a stale second run alone.
   A declared head that is not this pull request gives `review head does not match the pull request (review head <12>, current head <12>)`, naming both heads.
   An older well-formed second run on this head remains the signal.
   An edit does not refresh `created_at`.
   Write, markdown-only, guard-docs, and public-repository waivers still skip the local report only, never either review comment.
   `passes` stays an integer `>= 1`.
   The guard's ordinary leave-draft runs only when trusted config enables lifecycle reconciliation and `auto_ready`.
   Enforce mode alone does not leave draft.
   Restoring a write collaborator after the guard's own draft does not require `auto_ready`; it requires lifecycle reconciliation, GitHub `mergeable` true, no merge conflicts, a valid review completion, a second review comment that is not missing (or an opener of the guard's exception), and no second-run block.
   The author does not mark Ready when the guard performs either leave-draft.
5. Then the guard's leave-draft step (`isDraft=false`): the ordinary case when lifecycle reconciliation and `auto_ready` are both enabled, or the write-collaborator restore above when lifecycle reconciliation is enabled.
   Otherwise - and in every repository whose guard does not run, DFXswiss/agent included, also where `auto_ready` is set - the authoring session takes the step itself with `github.update_pull_request` and `draft` false once the reviews Ready needs name exactly the head ([ADR-1905](platform/adr/1905-an-authorized-agent-marks-ready-and-asks-the-hub-to-merge.md)); no person has to click Ready.

`agent allow --action pr-ready` only checks task state when spine is attached; it is not itself the leave-draft verdict.
Leaving draft is **Ready for review**, not pull-request completion.

### Visual review of screenshot baselines

The workflow for a head that only refreshes screenshot baselines after both reviews passed ([ADR-1525](platform/adr/1525-visual-review-of-screenshot-baselines-keeps-the-code-reviews.md), [a38.md](a38.md#visual-review-of-screenshot-baselines)):

1. Both code reviews of the reviewed head are clean: a Review 1 and a Review 2 comment with `defects` 0 that name it; without both nothing is carried.
2. The new baselines come from the repository's own render script, run outside the CI (in `DFXswiss/app` `node scripts/visual/render.mjs`).
   A session runs it with `test.run`, brings the images back with `workvm_sync` and the direction `from_run`, and commits them on the pull request's branch in a commit that changes nothing else.
   `from_run` keeps files the run no longer has, so the session deletes those the script lists as removed in the same commit.
3. A review session that did not author the change fetches the branch (`github.bundle`) and runs `agent a38 visual-record --repo <clone> --repository <owner/name> --reviewed <reviewed head> --head <new head> --images <dir>`.
   The command reads git alone, refuses a range the gates would not carry (exit 2 with the reason: code, Markdown or configuration beside the baselines, a mode, symlink or executable bit, a file that is no whole PNG, a head that does not contain the reviewed head), and writes the image of each changed baseline at both heads into `<dir>`.
4. The reviewer looks at every image pair; no build and no test suite runs for it.
5. It runs the command again with `--result approved` (or `--result rejected --defects <n>`) and `--output <file>` and returns the file's text; a review session may not post comments.
   The main session of the task posts it unchanged with `github.comment`, from the pull request author's account, as it posts the A38 review comments; findings of a rejection go into the comment's visible text or a second comment, never into the record.
   When Review 1 and Review 2 name two different heads, each needs its own visual review, since each compares another range.
6. The gates then count the Review 1 and Review 2 of the reviewed head for the new head: the approval gate and the guard for Ready, `github.merge`, the platform's Ready rule and auto-merge for the merge.
   They count the visual review only when its poster is the platform's App `dfx-agent[bot]` or a person with write access to the repository (read from GitHub at each judgement), so the author of a fork or any account without write access never approves baselines.
7. The light checks of the new head must run and pass, as for every head (next section).

The carry ends with the next push: a head with new baselines needs a new visual review, and a head with any other change needs both code reviews.

While the hub's switches `pull_records` and `pull_records_visual_review` are on, the review session gives its verdict with `review.verdict` and the field `visual` that `agent a38 visual-record` prints, and the hub stores it as a record of kind `visual_review`; the comment of step 5 is still posted.
While `records_decide` and `pull_records_visual_review` are on, the record alone counts: the hub refuses the comment (`visual_recorded`), and step 6 reads the newest record of the two heads instead ([pull-request-records.md](platform/pull-request-records.md#the-visual-review-as-a-record)).

#### Starting the light checks of a carried head

The CI gate of ADR-902 starts the light checks only for a Review 1 comment that names exactly the current head, and a visual review is none; in `DFXswiss/app` `.github/workflows/ci-after-review-1.yml` checks exactly that, also when it is run by hand.
So, until the companion change below exists, a person starts the light checks of a carried head:

- A person starts the light workflow for exactly the head: `gh workflow run pr.yml --repo DFXswiss/app --ref <branch> -f pr=<number> -f head=<head sha> -f base=develop` (its first step fails a run whose branch moved).
- No session starts them: the platform refuses that dispatch with `light_not_coordinated`, to a task in the working mode `coordinator` while the switch `coordinator_light_on_push` is off and to every other task always ([ADR-1478](platform/adr/1478-coordinator-light-checks-on-push.md) as amended on 2026-12-24).

No Review 1 comment is ever posted for a carried head to start its CI: that would present a code review that did not happen.

#### Companion adoption in DFXswiss/app

`DFXswiss/app` adopts the carry only with a change of its own, made by a person in that repository:

- `.github/workflows/a38-guard.yml` pins the guard action to a commit of this repository (today `4893350b5f6317a3f04a7a2607b44e03187acc10`); the guard's status `A38 / report (develop)`, which the approval policy requires, carries nothing until the pin moves to a release that holds ADR-1525.
- `.github/workflows/ci-after-review-1.yml` would start the light checks for a visual review of the current head only after a change that accepts the marker `<!-- A38-VISUAL-REVIEW:v1 -->` with the head, `approved` and `defects` 0, from a poster with write access or `dfx-agent[bot]`, while the guard counts the carry.
  Until then the start is a person's (above).
- The guard workflow runs on A38 review and report comments, on a completed `PR CI` run and on its sweep; a visual review comment alone does not start it, so it judges a carried head after the light checks or at the next sweep.

## Merge / completion

The client never merges.
Report the pull request as completed only after the merge is verified.

Auto-merge ([ADR-695](platform/adr/695-auto-merge-per-task-and-pull-request.md), "Owner decision of 2026-12-14: merge by default"): the hub - not a session and not a model - merges every finished pull request into an allowed base (`develop`) by itself, by default, with the organization's separate merge account.
Since [ADR-1276](platform/adr/1276-auto-merge-only-for-changes-that-alter-nothing-in-production.md) the hub merges by itself only a pull request whose head is in a class that changes nothing in production.
Since the owner decision of 2026-12-26 it merges by itself only the pull requests of an admin ([The hub merges by itself](#the-hub-merges-by-itself)).
Every other finished pull request into `develop` is merged on request ([ADR-1905](platform/adr/1905-an-authorized-agent-marks-ready-and-asks-the-hub-to-merge.md), the owner's decision of 2026-12-21).
An authorized agent - the authoring session with `github.merge`, a local agent or the hosted orchestrator with `agent-platform pr merge` - or a person asks the hub under the merge grant of the person it acts for.
An admin's own request into a base that is no release branch needs none, `github.merge` always does.
The hub's executor merges exactly the pinned head once every condition below holds.
No person's click and no separate approval is needed because the requester is an agent; without a grant the hub answers `no_grant` and names who provides it.
An agent asks only when its instructions ask for the merge: the task's instructions stay binding, and an order that says draft only, no merge or Ready only (the hand-off of `pr ready`) asks for no merge.
The classes are tests only, a bug fix with its test, and a feature behind a feature switch that stays off on staging and production (ADR-1276, correction of 2026-12-16).
A bug fix or a switched feature is declared in the pull request's text (`Auto-merge class: bugfix`, or `Auto-merge class: feature_off` with `Feature flag: <name>`), confirmed by Review 1 and Review 2 of the head (`Auto-merge class confirmed: <class>`) and checked by the hub on mechanical facts only.
A rules pull request declares no class; the hub merges it on an admin's release of exactly its head ([Rules documents](a38.md#rules-documents)).
Finished means, on exactly its current head: [the reviews a merge needs](a38.md#which-reviews-ready-and-a-merge-need) without an open merge blocker, checks that ran on it and all passed (the light checks among them), no conflict, no draft and no draft hold, no current change request, a pull request text that keeps the rule of CONTRIBUTING.md, and every other condition of ADR-695 §3.
Those reviews name exactly that head; every check run and status of the head and of GitHub's merge commit ran and concluded success, so a skipped, neutral or cancelled check fails.
A pull request that changes a rules document is finished for the merge only when it changes no file that is no rules document and an admin of the repository released exactly that head ([Rules documents](a38.md#rules-documents)); Ready does not wait for the release.
A review the hub carried over to that head names it as well ([Review records](a38.md#review-records)).
The one exception to the head they name is the visual baseline carry ([Visual review of screenshot baselines](#visual-review-of-screenshot-baselines)): the reviews name the reviewed head, and the approved visual review names the merged head.
Left out are only the runs of the workflows the trusted `.github/pr-guard.json` lists in `lifecycle.ignored_workflows` (matched by check suite, whatever their conclusion) and, for a run without a check suite, the cancellers' skipped `nothing to run` job, plus the unexpanded matrix placeholder.
A run of an ignored workflow is left out also when GitHub links it only to another pull request, such as one stacked on this branch.
Left out as well is a run GitHub concluded `skipped` of a workflow the base branch no longer has: an older branch still starts it ([ADR-695](platform/adr/695-auto-merge-per-task-and-pull-request.md), addendum of 2026-12-31).
It stays a check when the pull request changes that file itself, when the trusted file names the workflow as required, conditional or light, when a check run or another workflow run in its check suite is not skipped, when the base's workflows, the changed files or the complete lists of the runs do not read, and when the base has the workflow again before the hub finished its reading.
It also stays one when GitHub's list of the run's jobs does not prove each check run of the suite to be such a job, since a workflow can write a check run into the suite of another.
A head with nothing but such runs does not pass (`none`), and workflow runs that do not read keep `failure`.
The hub merges with the method the base allows (a merge commit, else a squash; DFXswiss/agent: a squash) and tells the task's session when it merged, when its merge executor refused the merge (GitHub's rules, a stale head, the workgroup's criteria or a person's cancel), and why a finished head cannot be merged.
When a finished head has no run of its light checks, the hub has the CI gate started once for that head and merges once they are green.
A person who sets a pull request's auto-merge to `off` keeps it out; the workgroup's switch stops all of it.
A person merging a finished pull request by hand is a bug of the hub, not the process.
The hub merges no release pull request by itself.
An agent merges the finished one `develop` -> `staging`, and only a person the one into a production branch ([the A38 method](a38.md#ready-and-who-merges)).
A person still merges every pull request from a fork and every pull request that changes a protected path of ADR-695 §4, this document included.
An admin who merges a rules pull request themselves has released it by that act.
On agent.dfx.swiss a person does that through their own GitHub account, without a merge grant and also past an open condition they name (`CONTRIBUTING.md`, "A person's own act", [ADR-3726](platform/adr/3726-what-a-person-may-do-on-github-works-on-the-platform.md)).
The platform's merge is verified like a
person's: the pull request is completed once GitHub reports it merged.

### The hub merges by itself

While the hub's switch `hub_self_merge` is on, merging a finished pull request into an allowed base (`develop`) is the hub's work alone, and nobody asks it to ([KONZEPT E-60](platform/KONZEPT.md#e-60), supplement of 2026-12-24).
While it is off, the rules above hold as written.

- **Only an admin's pull request** (the owner's decision of 2026-12-26, [ADR-695](platform/adr/695-auto-merge-per-task-and-pull-request.md), addendum of that day), in every repository, DFXswiss/agent included.
  The hub merges a pull request by itself, and takes a draft out of draft for that, only when the person of the task that created it is an admin of the organization at that moment.
  A task that pushed to it, reviewed it, fixed it or asked for it says nothing, and neither do the title or the author GitHub shows; with several creating tasks, each must be an admin's.
  Every other pull request waits `not_admin`: one of a member, and one no task of the platform created, since the hub then cannot tell whose it is.
  The setting `on`, the working mode `auto_merge` and a class lift nothing of it.
  A person merges such a pull request as before, by a request under a merge grant or through their own GitHub account, or an admin's merge order covers it.
  The release of a rules pull request lifts it as well, for that pull request and head alone ([Rules documents](a38.md#rules-documents)).
- **A merge owner's pull request without any further hold** (the owner's decision of 2026-12-28, [ADR-695](platform/adr/695-auto-merge-per-task-and-pull-request.md), addendum of that day).
  The organization names the persons whose pull requests the hub merges at once (`agent-platform repo merge-owner`, `GET`/`PUT /v1/orgs/{org}/merge-owners`); a name counts only while its person is an active admin, and the organization's creator is one from the migration on, unless the organization is private or the creator is no longer an active admin.
  Such a pull request is one whose every creating task is such a person's, or, with no creating task, one whose author on GitHub is that person's confirmed account and nobody else's.
  In both ways every task that pushed to it, rebased it or fixed its conflicts must be such a person's as well; one of anybody else's makes it nobody's.
  A push made directly on GitHub, outside the platform, writes no row and is not seen.
  Outside the core repositories only a pull request a platform task created counts: the hub has no row of any other there and cannot decide it.
  For it `not_admin`, `not_eligible` and `protected_path` fall away, the built-in list and `auto_merge.protected_paths` alike: a change of `.github/`, of the guard or of the auto-merge code is merged after its reviews and checks like any other.
  So a session of such a task can change the merge gate itself, with only the reviews and the checks in between; the owner accepted that.
  What stays: [the reviews a merge needs](a38.md#which-reviews-ready-and-a-merge-need), green checks, no conflict and no change request, the text, the merge method, the workgroup's criteria and switch, `off`, the draft hold, `waits_for`, `earlier_open`, the freeze, a fork, every release base and a base outside `auto_merge.bases` (a stacked pull request is never merged into its parent's branch).
  `rules_mixed` and `rules_release` stay as well, for the pull request of a merge owner like for every other ([Rules documents](a38.md#rules-documents)).
  A core pull request with no link to a task the hub decides in its own pass, in the organization's default workgroup; it asks once per head, again only after a refusal whose reason passes and at most three times; why it waits stands in the audit row `pr.merge_held`.
- **Every finished pull request of an admin.**
  No class of ADR-1276 is needed: the class stays in the facts and in the audit as information, and neither `not_eligible` nor a missing request holds a merge.
  Every other condition of "Finished" above holds unchanged, on exactly the current head.
- **At once.**
  The pass of the hub's reader that sees the last condition fulfilled decides the pull request and hands it to the merge executor; a sweep every few seconds only catches what no such pass brings, for example the end of a freeze.
  Where the hub has to take the base in first, it does so at once and merges as soon as the light checks of the new head are green; the reviews stay valid over that merge, and none is asked for again.
  No merge request waits in a queue until the base has moved and its head is stale.
  Every wait inside the merge process is a priority 1 defect: the Agent API reports it, and it is repaired, never accepted.
  The running light checks and a merge condition that is not fulfilled are no such wait.
  The hub does not meet this everywhere yet: the open defects stand in the [amendment of ADR-1660](platform/adr/1660-merge-requests-merge-grants-and-one-merge-executor.md#amendment-of-2027-01-02-a-merge-never-waits).
- **The reviews finish a draft.**
  "Draft" alone holds nothing: once the reviews Ready needs are recorded at the head without a merge blocker, the hub takes the draft out of draft itself.
  Neither a session that still works on the pull request nor a prompt that is not delivered yet holds it (the owner's decision of 2026-12-26).
  A new commit of the branch's own starts the conditions anew; a clean merge of the base keeps the reviews and needs only its checks.
- **When the hub merges is a setting** per repository and target branch: which reviews the hub waits for, and where the live value is read, is in [Which reviews Ready and a merge need](a38.md#which-reviews-ready-and-a-merge-need) alone.
  An admin changes it on the page "When the hub merges" or with `agent-platform repo merge-rule set`, and the hub's next decision follows it.
  A rule of `main` can only demand that the release gate passed, and it counts from the next build of the pull request's facts on, within minutes.
  A rule never lets the hub merge by itself what does not come from an admin: such a pull request still waits `not_admin`, except a rules pull request an admin of the repository released.
  No rule releases a pull request that changes a rules document either.
- **An admin may release one pull request, or one task with every pull request of it, from the wait for Review 2**: what this release does and where it is set is in the same section alone.
  Like a rule it lets nothing merge that waits `not_admin`, `rules_release` or for another condition of this page.
- **Where Review 2 follows the merge**, the hub takes the draft out of draft once its checks passed.
  Review 2 stays mandatory for the same head, and what it finds after the merge is repaired in one follow-up pull request.
- **A person still holds a merge back**, each with a reason the pull request's page shows: the merge freeze of the organization, `off` on the pull request, the workgroup's switch, and the draft hold (a person sets the pull request back to draft).
  A pull request that must stay open although it is finished, for example one that switches a feature on at a chosen time, is set to `off`, not kept as a draft; a session may set `off` too, and only a person or their agent with full access takes it back.
  Each holds the hub and the sessions; the merge a person makes through their own GitHub account names it as a condition and goes past it.
- **A wait for a person the hub keeps, or an earlier pull request, holds Ready and the merge** ([ADR-695](platform/adr/695-auto-merge-per-task-and-pull-request.md), addendum of 2026-12-25), whichever way the hub was asked.
  The wait holds until a person ends it on agent.dfx.swiss; a label on GitHub holds nothing.
  A line `Merge order` that names an earlier pull request (`#N first` or `after #N`) holds until that pull request is no longer open; one closed without a merge holds nothing.
- **A pull request that changes a rules document waits for its release**, whichever way the hub was asked ([Rules documents](a38.md#rules-documents)).
  It waits `rules_release` until an admin of the repository releases exactly its head, and a new head needs a new release.
  With the release the hub merges it once every other condition holds, without a class or a merge order: the release lifts `not_admin` and `not_eligible` for that head and nothing else.
  One that also changes a file that is no rules document waits `rules_mixed` until it is split.
- **No merge ends in silence.**
  A refused or failed merge is told to the pull request's task with its reason, and the hub tries again on the next change that can fulfil the condition.

It lifts nothing for a release pull request, a pull request from a fork or one that changes a protected path of ADR-695 §4.
A request with `github.merge` or `agent-platform pr merge` stays possible and changes nothing for a pull request the hub merges anyway.

What the release pull request into `main` needs before its merge (fresh results of the heavy tests, a release review and
the Cloudflare security review) is the [A38 test and review protocol](a38.md#test-and-review-protocol)
([ADR-1065](platform/adr/1065-a38-test-and-review-protocol.md), [ADR-2559](platform/adr/2559-releases-need-fresh-results-of-the-heavy-tests.md)).

## Related documents

- [CONTRIBUTING.md](../CONTRIBUTING.md) — repository contributing contract; defers lifecycle timing to this file
- [AGENTS.md](../AGENTS.md) — short agent entrypoint
- [DESIGN.md](../DESIGN.md) — product rules; error-fix opens drafts under this lifecycle
- Spine and pr-review skills — checklist bookkeeping and review gates
- [a38.md](a38.md) / [a38-guard.md](a38-guard.md) — A38 measurement, report, and Ready join (draft timing follows this lifecycle)
