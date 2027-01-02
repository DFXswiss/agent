# ADR-1153: A merge never waives Review 2 or its fixes

Status: Accepted (2026-12-14, decision of the owner).
Extends [ADR-094](094-rights-profiles-and-agent-roles.md) (the checks of `github.merge`), [ADR-695](695-auto-merge-per-task-and-pull-request.md) (the conditions of auto-merge) and the system's completion of a task (HOT-53, `agent_hub.tasks.completion`); it weakens no rule of them.
Builds on [ADR-1137](1137-the-hub-keeps-the-pull-requests-of-the-core-repositories.md) (the hub's state of the core pull requests).
Status of 2026-12-21 ([ADR-1932](1932-the-minimum-runner-version-rises-for-vm-operation-only.md), WP-29c): the rules stand, but the hub applies them alone - the pre-check of `github.merge` on a runner no longer refuses with `review_rule=<code>` or `checks_rule=<code>`; the hub's merge executor judges the reviews, the Review 2 model and the light checks of exactly the pinned head.
Amended on 2026-12-24 (decision of the owner): Review 2 no longer holds a merge into `develop` of DFXswiss/agent ([amendment](#amendment-2026-12-24-merges-into-develop-of-dfxswissagent)).
Amended on 2026-12-26 (decision of the owner): when the hub merges is a setting per repository and target branch, no constant of the code ([amendment](#amendment-2026-12-26-when-the-hub-merges-is-a-setting)).
Amended on 2026-12-26 by [ADR-2930](2930-a-review-stays-valid-when-the-head-only-takes-develop-in.md): a review record the hub carried over to a head that only takes the base branch in counts as a review of exactly that head.
Since 2026-12-27 that holds too when the merge conflicted in nothing but Markdown and CSV files, and at a head whose own commits change nothing but CSV files ([ADR-3588](3588-csv-files-are-no-change-and-a-markdown-conflict-keeps-the-reviews.md)).
Amended on 2026-12-27 (decision of the owner): a merge blocker any review recorded at the head holds every merge, there as well ([amendment](#amendment-2026-12-27-a-recorded-merge-blocker-holds-every-merge)).
Amended by [ADR-3374](3374-a-new-ignore-of-a-test-row-names-its-repair-task.md) (2026-12-27): the setting of a repository and target branch also says whether an ignored test run must name its repair (`repair_ignores`).
Amended by [ADR-3478](3478-review-1-then-the-light-checks-then-the-heavy-runs.md) (2026-12-28): the setting also says whether a repository owes the verified verdict on its heavy test rows (`verified_rows`).
Amended by [ADR-3826](3826-the-hub-judges-the-database-change-notice.md) (amendment of 2026-12-28): the setting of a repository and target branch also says whether the hub judges the database change notice itself (`database_notice`).
Amended on 2026-12-27: the setting also names the bases `main` whose releases wait for their release gate ([amendment](#amendment-2026-12-27-a-release-waits-for-its-gate-by-the-setting)).
Amended on 2026-12-28: only the setting names them, no constant of the code ([amendment](#amendment-2026-12-28-no-constant-names-a-release-gate)).
Amended on 2026-12-28 by [ADR-3726](3726-what-a-person-may-do-on-github-works-on-the-platform.md): a person may merge past a missing review or check through their own GitHub account ([amendment](#amendment-2026-12-28-a-persons-own-merge)).
Amended on 2026-12-30 (decision of the owner): an admin may release one pull request, or one task with every pull request of it, to merge after Review 1 ([amendment](#amendment-2026-12-30-an-admin-releases-one-pull-request-or-one-task)).

- [KONZEPT](../KONZEPT.md): none
- Deviates from DESIGN.md: no
- Summary: Every merge needs Review 1 and Review 2 of exactly the merged head, and Review 2 without any defect, for every opener (`one_review_authors` waives nothing for a merge).
  Where the approval policy names a model for Review 2 of a base, a Review 2 of another model does not count.
  `github.merge` and auto-merge refuse every other head with a code that names what is missing.
  They also refuse a head whose light checks, as the repository's trusted `.github/pr-guard.json` names them, did not pass in their newest run on exactly that head.
  A merge outside the platform leaves an obligation on the task that opened the pull request, which the platform instructs and which keeps the task open until the reviews are posted and every fix is merged.

(Numbered after its pull request, `adr/README.md`.)

## Context

The owner, 2026-12-14, verbatim:

> dir ist schon klar dass ein merge nicht bedeutet auf review 2 und allfällige fixes zu verzichten?

> stelle sicher dass dieser fehler nicht nochmals passiert! sowohl auf agent ebene wie auch auf deinem persönlichen harness ebene

Pull requests of this repository were merged with no Review 2 at all (#1016, #1046, #1105, #1108, #1133, #1142), with reviews of an older head (#947, #1137), with a Review 2 of another model than the one asked for (#1087), and with an open Review 2 defect that a later pull request fixed (#1103, fixed by #1124).

Why they passed:

- `github.merge` checked the workgroup's merge criteria (platform verdicts, separate duties, GitHub approvals, checks), the text of the pull request and the migrations, but it never read the A38 review comments on the pull request.
- The approval gate (`agent/approval`, ADR-871) judges the A38 review rule, but it lets a Review 2 with defects that do not block the merge pass, does not know a model of Review 2, and the merges of the platform did not read its verdict.
- Auto-merge required a clean Review 2 (`review2`), but no model.
- A person's merge on GitHub passes no check of the platform at all.
- `one_review_authors` of the trusted `.github/pr-guard.json` lets one review suffice for its openers, and the account that opens the platform's own pull requests is listed there: a waiver of Review 2 for those openers would let exactly the merges of this incident through with Review 1 only.

## Decision

1. **The review rule of every merge** (`agent_runner.github.review_rule`).
   On a base of a repository the shipped approval policy serves whose rule asks for `a38` reviews, a merge needs, at exactly the head that is merged:
   Review 1 (the A38 guard's choice of the first run), Review 2 (the guard's choice of the newest second run) with `defects` 0, and, where the base names `review2_model`, that model number on every pass lane of Review 2.
   An `n_a` Review 2 of a Markdown-only pull request has no pass lane, and its lanes carry no model number (the guard counts an `n_a` lane only with `id`, `result` and `evidence`): where the base names `review2_model` it does not count, and the merge is refused with `review2_model`, whose sentence asks for a Review 2 with pass lanes of that model.
   A repository's override that leaves out a base the central policy lists does not drop its reviews: the rule keeps the central base with its reviews and its model.
   A review of an older head counts only where the A38 rule keeps it (every later change is a `.md` file).
   A Review 2 the A38 guard carries over a head that only merged the base ([ADR-1193](1193-reduced-review-of-merge-only-and-markdown-only-heads.md)) counts for Ready only, never for the merge: such a head needs a Review 1 and a Review 2 that both name it, and without that Review 2 the merge is refused with `review_head_mismatch`.
   This holds for every opener: `one_review_authors` of the trusted `.github/pr-guard.json` does not waive Review 2 for a merge, and the rule does not read that file.
   The list keeps its meaning for Ready (the A38 guard's status); whether it stays as it is, is a person's decision, and this decision does not change the file.
   The comments are read with the guard's own selection and parser (`agent_cli.a38_review`), never a second parser.
2. **Refusals.**
   `github.merge` (its pre-check and its executor right before the merge call) and the attempt of auto-merge refuse with `rights_denied` and `review_rule=<code>`, the first that holds:
   `review_unreadable`, `review1_missing`, `review_head_mismatch` (a review of an older head with code changes after it, or of a head that is not this pull request), `review2_missing`, `review2_defects`, `review2_model`.
   Auto-merge's fact `review2` is `missing` for a Review 2 of another model and for an opener of `one_review_authors` without Review 2, and the hub orders an auto-merge only for `clean`; `waived`, the word of an older runner, no longer passes.
   The release pull requests (bases whose reviews are `none`) keep their own rules, and a repository the policy does not serve has none of these.
3. **The model.**
   The approval policy names the model per base (`bases.<base>.review2_model`, only beside `reviews: a38`); a repository's override may not change it.
   The shipped policy names `claude-fable-5-2` for `develop`.
   Amended by [ADR-1882](1882-review-2-prefers-the-accepted-second-program-model.md): a base may also name a preferred model with its agent program, which Review 2 must name instead once the hub decides from the release's acceptance that the program is accepted; the shipped policy prefers `gpt-6.3-astra` for `develop`.
   Amended by [ADR-1932](1932-the-minimum-runner-version-rises-for-vm-operation-only.md) section 2: the preferred model applies only while every device the hub gives gate work also takes the decision.
   Amended by [ADR-1882](1882-review-2-prefers-the-accepted-second-program-model.md), amendment of 2026-12-23: whenever the preferred model cannot be used for a pull request's task, Review 2 runs with the base's `review2_model`, and that Review 2 counts for the pull request beside the preferred one.
   Amended again by ADR-1882, second amendment of 2026-12-23: for a pull request one of whose tasks cannot start the preferred model at all, the hub names the base's `review2_model` before any reviewer is asked for, and every gate counts it.
4. **The obligation of a merge outside the platform** (`agent_hub.tasks.obligations`, migration `20261214132141_merge_obligation`).
   The device that reports what became of a task's pull request (`POST /v1/device/pr-outcomes`) reports every merged one with its review facts at the merged head, two words (`review1`, `review2`), never a comment.
   The hub decides which facts the device reads: its answer asks for them (`read_reviews`) while none were read for the link, and again while the link's obligation waits for its reviews or its instruction, at most `FACTS_PER_ANSWER` links per answer.
   The links whose facts were never read come first, then the re-reads, so re-reads never keep a link waiting for its first facts.
   The device reads them on that order with the same rule and reports them with its next report; until then it reports `unread`, and for a base whose rule asks no A38 reviews both words are `none`.
   The hub keeps the facts per link (`merge_review`, append-only).
   A merged link of a device that reports facts and whose facts were never read keeps its task open (waiting `reviews`): the absence of facts is never taken as clean reviews, also not in the first round of a device after its restart.
   An older device sends no facts; its merged link opens nothing and keeps nothing open, as before this decision.
   The hub decides: a merged link whose read facts are not complete and clean opens an obligation, whoever merged; a merge the platform allowed has complete and clean facts and opens none; `unread` and `none` open none.
   The hub also uses its own state of the pull requests of the core repositories ([ADR-1137](1137-the-hub-keeps-the-pull-requests-of-the-core-repositories.md): `core_pull`, `core_pull_change`, `core_pull_task`) instead of a second record of them.
   Every minute the job `pulls.merge_obligations` reads each merge into a base with A38 reviews that the hub recorded, never a release pull request, and opens an obligation for the responsible task where the hub's facts decide alone: no Review 1 comment at all, no Review 2 comment at all (no opener is waived), or a Review 2 of the merged head with a defect.
   It takes the review counts only from a `core_pull` row whose counts are known at the merge: the reader or the reconciliation of ADR-1137 wrote it (`written_by` not `delivery`) at or after the merge (`read_at` not before `merged_at`).
   Requirement for the writer of ADR-1137: a `core_pull` row created only from the merge's delivery carries review counts nobody read (0 by default); it is written with `written_by` `delivery`, and the reader reads the review comments of the merged head after the merge and writes the row again, so that counts of 0 never stand for "no review" and open no false "merged, review pending".
   The model of Review 2 and a later Markdown-only change are known only to the device's facts, which decide the state once a device reports them.
   Where the base names `review2_model`, the hub's facts alone open an obligation or keep it open but never close it on a Review 2 without a defect; only a device's facts close it then, or after a Review 2 defect the merged fix pull request.
   The device's facts have no word for a waived Review 2: an opener of `one_review_authors` without Review 2 is `missing`.
   A device's report names a merged pull request of a core repository in the clear (`pull`, only for the repositories the hub's answer names in `core_repos`), so the link joins the obligation of that pull request and one merge has one obligation.
   Every answer names the core repositories of every organization of the device and of its items, also for a page of a report without an item of an organization, so the device keeps the newest list and no page drops one.
   Its state is `review` ("merged, review pending") while a review of the merged head is missing, stale, unread or of another model, `fix` ("merged, fix pending") once both reviews are there and Review 2 found a defect, and `met` when the reviews are there and, after a defect, the fix pull request merged.
   The fix pull request is another pull request of the same task whose merge came after the Review 2 defect was first seen (the first facts with `review2` `defects`), whenever it was opened; a pull request that merged before the defect was known fixes nothing.
   For a link that is its merge time at GitHub (`outcome_at`); the base of a link is repository data that stays on the device, and the task's pull requests target the base branch.
   A link whose `outcome_at` may be the hub's time of a read of the conflict watch (ADR-608) is no fix: a link no device reports (a `github.merge_base` row), and a merge the hub booked from the watch while it waits for its device's review facts.
   For an obligation of a core pull request it is a core pull request of the same task into the same base, by its `merged_at`.
   The obligation and every change of it are append-only rows (E-66); nothing is removed.
5. **The instruction.**
   The hub's answer orders the instruction and names the session it goes to (`session_id`: the task's newest main session on the reporting device).
   The device hands that session the platform's instruction (sender line `PLATFORM_OBLIGATION`) through the branch keeper's way of handing a notice (`obligations.notify` since ADR-1316 P9a): run the missing reviews at the merged head, post them on the merged pull request, fix every defect in a follow-up pull request into the base branch.
   The device names the obligation `instructed` in its next report, which ends the order.
6. **Not done while open.**
   A task with an open obligation, or with a merged link whose facts were never read, is not booked as completed by the system (waiting `obligation` or `reviews`), and its own `task.complete` does not close it.
7. **What stays on the device** (rule E-76, [ADR-820](820-a-device-decides-nothing.md) section 3).
   The device decides none of this: the hub names the facts to read, the session to instruct and what an obligation is.
   The review check inside the executor of `github.merge` is the operation's own check, as the text rule and the migration rule are (`text_refusal`, `migration_refusal`), and auto-merge carries out the hub's order with the same check right before the merge call.
   `docs/platform/runner-logic-inventory.md` records both modules with what they do.
8. **Visible.**
   `GET /v1/workgroups/{wg}/pr-links` shows each link's obligation (state, opening time, fix pull request), and `?state=obligation` lists the open ones.
   The single read `GET /v1/workgroups/{wg}/pr-links/{epoch}/{tag}` and the link of the involvement read (`GET …/pr-involvement/{epoch}/{tag}`, `GET /v1/me/pr-involvement`) carry it too, so `pr show` names it.
   A merged pull request is no open pull request, so the open list (`state=open`), its counts and its index stay as they are; the open obligations are their own list instead.
   The web page "Pull requests" of a workgroup leads to the sub-page "Merged, reviews or fixes pending" (`/o/:org/pulls/obligations`, `/o/:org/w/:wg/pulls/obligations`), and `agent-platform pr list --obligations` lists them, both from `?state=obligation`.
9. **No feature switch.**
   This is a fix of the enforcement of an existing rule.
10. **The light checks of every merge** (`agent_runner.github.checks_rule`, follow-up of 2026-12-14).
    `github.merge` read the checks of the head only when the workgroup's criterion `checks_green` was on or agent CI's gate named the repository.
    So #1203 merged at head `0da6a4fa` while `github.get_checks` answered `failure`.
    `merge.checks_state` also counts a cancelled run that a newer run of the same name on the same head replaced as a failure, so that answer does not tell a failed light check from a replaced one.
    Now `github.merge` (its pre-check and its executor right before the merge call) and auto-merge (its `checks` fact and its attempt right before the merge call) judge the light checks of exactly the merged head, whatever the workgroup's criteria say.
    The light checks are the ones the repository's trusted `.github/pr-guard.json` on the default branch's tip names, the file auto-merge already reads; the device keeps no list of its own and no new key is added.
    The workflows and checks its `lifecycle` requires (`required_workflows`, the selected `conditional_workflows` and their `required_checks`) need a run on the head.
    The other workflows of `workflow_approval.workflows` count once they ran on the head: the gate of ADR-902 starts `platform-static` only for its paths (ADR-863 point 3), so a head without its run is no missing check, while a run that did not pass blocks.
    For this repository that is `check` of `platform-pr-check`, required, and `static` of `platform-static`, judged when it ran.
    Changed by [ADR-1921](1921-the-develop-merge-gate-requires-the-release-gates-light-jobs.md): `static` of `platform-static` is required in `lifecycle` like `check`, and the gate starts it for every pull request, so a head without its run is a missing check here.
    The workflow runs and check runs of the head commit count whatever their event, so a release pull request's light checks, the push runs of its head commit (ADR-957), count as such; no release pull request is exempt.
    Per workflow (`created_at`, then ID) and per check name (ID) only the newest run decides: a run cancelled because a newer run of the same name replaced it is no result, a newest run that is cancelled, neutral or failed is.
    A skipped check run is no success.
    A skipped workflow run checked nothing: an older run of that workflow on the head that did work decides (`automerge.workflows_state`, auto-merge's judgement of its required workflows), and a workflow whose only runs are skipped did not pass.
    Counting every newest skipped workflow run as a failure would refuse a head whose run that did work is followed, on the same commit, by a run whose jobs a condition skipped (a later event of a workflow with `if:` conditions), although nothing changed, and would judge a required workflow other than auto-merge does.
    A head that does not pass is refused with `rights_denied` and `checks_rule=<code>`, the first that holds: `light_unreadable` (the trusted file is out of form), `light_failed`, `light_pending`, `light_missing`; the sentence names the checks.
    A repository whose trusted file names no light check, or that has none, has no light checks here.
    The check is the operation's own check like `text_refusal` (E-76), and `docs/platform/runner-logic-inventory.md` records the module.

## Consequences

- A merge refused by the rule names the missing review and the fix; the session posts the review for the head and asks again.
- A person who merges on GitHub without the reviews does not lose them: the task stays open and is instructed.
- The approval gate's own judgment stays as it is; a person who merges on GitHub reads this rule in CONTRIBUTING.md ("A merge never waives Review 2 or any fix").
- An obligation is noticed for pull requests a task opened through the platform and, through the hub's own state of ADR-1137, for every core pull request with a responsible task; a pull request without a task has nobody to instruct.
  The hub's state of the core pull requests is written by the reader of ADR-1137, so until that reader runs, the device's reports alone open obligations.
- An obligation the hub opened from its own state reaches the task's session once a device reports the task's link of that pull request; until then it is recorded, shown on the link once joined and blocks the completion.
- A task whose main session is not on the reporting device, or not running and not resumable, gets the instruction once a session of it runs there; the obligation is shown and blocks the completion meanwhile.
- A merged link whose facts never read (a repository the task's identity can no longer read, a policy that does not load) keeps its task open with waiting `reviews` until a person closes the task: the platform fails closed.

## Amendment (2026-12-17): the hub's carry-over record counts as Review 1 and Review 2

David May, an owner of this repository, decided on 2026-12-17 after the analysis of task #1654 was explained to him, in his words: "macht das alles sinn? falls ja dann go" ([ADR-1468](1468-carry-over-of-reviews-in-the-coordinator-mode.md), "Owner decision of 2026-12-17").

- A carry-over record written by the hub counts as Review 1 / Review 2 of a new head when the hub proves the task's own diff did not change: the identical tree on the same merge base (also a message-only change), or the identical patch-id of the own diff against the merge base after a base move.
- The record names the new head and carries the evidence: the older reviewed head, its review comment, and the tree SHA or the patch-id.
- The hub writes such records only for tasks in the working mode `coordinator` in a public repository, while its switch `coordinator_review_carry` is on (ADR-1468 sections 1, 2 and 4) and the review comments decide, that is while `records_decide` is off (ADR-1468, amended on 2026-12-31).
  While the records decide, only the carried review record of [ADR-2930](2930-a-review-stays-valid-when-the-head-only-takes-develop-in.md) counts for a new head.
- A carried Review 2 counts only where the older head's Review 2 reports the integer defects 0 and, where the base names `review2_model`, names that model on every pass lane (decision 3).
- The full suite still runs on the new head, and its light checks must pass there (decision 10).
- Heads whose conflict resolution changed the own diff keep the reduced review of ADR-1193.
- Everything else of this ADR stays strict: Review 1 and Review 2 do not run in parallel, and a Review 2 with any defect blocks the merge.
- Decision 4 counts the record today: a merged head whose runs the hub carried owes no review; a record written while the switch was on keeps counting for its head after the switch is off.
- Decisions 1 and 2 (`github.merge`, the device's check of auto-merge) and the Ready rule of ADR-1298 read only the review comments on GitHub and do not count the record yet; the gap and its follow-up are ADR-1468 section 6.

## Amendment (2026-12-24): merges into develop of DFXswiss/agent

Decision of the owner of 2026-12-24, for pull requests into `develop` of DFXswiss/agent only.
It replaces the Review 2 condition of decision 1 and of [ADR-2294](2294-three-classes-of-finding-and-the-merge-condition.md) for these merges.

- **The condition.**
  Such a pull request may be merged as soon as Review 1 is clean (its record names no merge blocker) and both light checks (decision 10) are green, all at the same head.
- **Review 2 no longer holds this merge, but it stays mandatory.**
  It is requested for the same head after the clean Review 1 and runs on after the merge.
  Its findings are repaired at once in one follow-up pull request.
- **Unchanged.**
  Merges into `staging` and `main`, and every other repository, keep their conditions.
  A conflict and a red or missing light check hold a merge as before.
  A pull request that changes a protected path ([ADR-695](695-auto-merge-per-task-and-pull-request.md) section 4) is still merged by a person, never by the platform on its own.
  The 100 ms rule ([ADR-1191](1191-every-hub-api-call-answers-within-100-ms.md)) holds as before.
- **The platform's own gates are stricter than this rule.**
  The hub's merge executor, its stored decision and auto-merge, the approval gate (`agent/approval`) and the Ready rule ([ADR-1298](1298-no-ready-before-review-1-and-review-2.md)) still ask for a clean Review 2 while the hub's switch `hub_self_merge` is off; at the approval gate only the owner's Review 2 waiver lifts a missing one.
  A merge without one is therefore made outside the platform and leaves the obligation of decision 4 on the responsible task, which stays open until Review 2 exists and the fix of a defect it found is merged.
- **While the hub's switch `hub_self_merge` is on, the hub carries this rule out itself** ([ADR-1276](1276-auto-merge-only-for-changes-that-alter-nothing-in-production.md), "Amendment (2026-12-24)").
  Its stored decision, auto-merge, the merge executor and its own Ready then ask such a pull request for Review 1 and the checks, and a missing Review 2 does not hold the merge (`agent_hub.automerge.selfmerge.review2_after`).
  Since the amendment of 2026-12-26 the organization's setting names the repositories and bases this holds for.
  Changed on 2026-12-27: a Review 2 that has recorded a merge blocker at the head does hold it ([amendment](#amendment-2026-12-27-a-recorded-merge-blocker-holds-every-merge)).
  The hub takes such a draft out of draft only once its checks passed, also while a session of its task still works, since that session runs Review 2.
  Since 2026-12-26 it does this by itself only for a pull request of an admin; every other one waits for a person ([ADR-695](695-auto-merge-per-task-and-pull-request.md), addendum of 2026-12-26).
  Its merge leaves the same obligation of decision 4.
  An `agent/approval` the approval gate writes on such a head still holds it while it is red.
- **Leaving draft.**
  The pull request stays a draft until the condition above holds.
  Whoever then merges it outside the platform takes it out of draft on GitHub right before the merge, since GitHub merges no draft; every other way out of draft keeps the Ready rule.

## Amendment (2026-12-26): when the hub merges is a setting

Decision of the owner of 2026-12-26: a rule of the organization about a repository, a branch or a person is a setting, never a constant in the code.
The amendment of 2026-12-24 stood in the code as such a constant; it is now one value of a setting.

- **The setting.**
  `hub.core_merge_rule` (migration `20261227090552_core_merge_rule`) keeps, per organization, repository and target branch, when the hub merges a finished pull request.
  `review1`: after a clean Review 1, and Review 2 follows the merge as the amendment of 2026-12-24 says.
  `both`: after both reviews, which also holds without a rule.
- **Whose pull requests.**
  With `review1` the rule holds for `all` pull requests or only for those of `admins`: the creating task of the pull request belongs to an admin of the organization by the hub's verified membership at the decision (`agent_hub.automerge.admins`).
  An unknown task, person or membership is no admin's, so both reviews hold.
  `both` holds for every pull request.
- **Who changes it.**
  An admin of the organization, on the page "When the hub merges" (`/o/:org/settings/merge-rules`), with `agent-platform repo merge-rule set` or `PUT /v1/orgs/{org}/merge-rules`.
  A member and a session read it (`GET`), and a session never changes it (`403 mode_needs_instruction`).
  Each change is the audit row `org.merge_rule` with the person, the repository, the base and the values before and after, and the replaced row stays in `hub.row_history` (E-66).
- **It acts at once.**
  Every statement that decides Ready or a merge reads the setting itself (`agent_hub.automerge.mergerules.FACT`), the merge executor's last check before the merge included, so a change needs no deploy and no new build of the facts.
- **It loosens nothing else.**
  The setting lifts the condition of a Review 2 that is not there yet alone; a merge blocker recorded at the head ([amendment of 2026-12-27](#amendment-2026-12-27-a-recorded-merge-blocker-holds-every-merge)), conflicts, red or missing checks, protected paths, holds, the freeze and an auto-merge set to `off` keep their conditions.
  `staging` and `main` take no rule: the table and the route refuse them (since 2026-12-27 `main` takes [the one that adds a condition](#amendment-2026-12-27-a-release-waits-for-its-gate-by-the-setting)).
  It acts only while the hub merges by itself (the switch `hub_self_merge`), as the constant did.
- **The values of 2026-12-26.**
  The migration carries over `develop` of DFXswiss/agent: `review1` for all.
  It also writes the value the owner gave with this decision for `develop` of DFXswiss/app: `review1` for the pull requests of admins.
  Added on 2026-12-30: these are the values of their date, and `docs/a38.md`, "Which reviews Ready and a merge need", alone says which reviews are needed and where the live value is read.
- **The device's approval gate** (`agent/approval`).
  `limits.review2_after` of the device state names the rules for every pull request.
  For a rule for admins the gate asks per pull request (`follows=1` of `GET /v1/device/core-reviews/{owner}/{name}/{head}`, hub API 16), and a runner from before that keeps holding such a merge on Review 2.
  Added on 2026-12-27: that answer, the setting as it is now, decides for every rule; the list of the device state, as old as the device's last read, counts only for a hub that cannot be asked.
  The gate also names the base GitHub shows (`base`, hub API 18), and the hub says that Review 2 follows only when it keeps the pull request with that base, so one retargeted since the hub's last read is not judged by the rule of its old base.
  A head the gate judged before a change is judged again on the pull request's next event or on the gate's hourly pass.
- **The principle is a review rule.**
  A pull request that adds or widens a constant with such a rule has a merge blocker (`REVIEW.md`, "Three classes of finding").
  The constants that stood in the code before are listed in the pull request of this amendment (#2951) for the owner's decision.
  The release branches whose runs a session never re-runs are such a setting since 2026-12-29 ([ADR-3800](3800-re-run-of-workflow-runs-in-every-repository.md#amendment-2026-12-29-the-release-branches-are-a-setting)).
- Contract: `contracts/changes/ADR-1153-merge-rules.md`.

## Amendment (2026-12-26): a reduced Review 2 of a conflict resolution counts for the merge

While the review records decide, a head whose line holds nothing but merges of the base since its last clean reviews gets a Review 1 and a Review 2 that read only the conflict resolutions ([ADR-3099](3099-the-review-of-a-conflict-resolution-reads-only-the-resolution.md)).
Both are records that name exactly the merged head, so decision 1 holds unchanged and both count for the merge.

## Amendment (2026-12-27): a release waits for its gate by the setting

DFXswiss/packages has a release gate since DFXswiss/packages#409 ([ADR-1065](1065-a38-test-and-review-protocol.md) section 12), and the ruleset of its `main` does not require the gate's status.
That the hub waits for it is a rule about a repository, so by the amendment of 2026-12-26 it is a value of the setting and no new entry of the constant `inputs.DECLARED_GATES`.

- **The value.**
  `hub.core_merge_rule` takes the value `release_gate` for the base `main` (migration `20261227185500_core_merge_rule_release_gate`): the hub merges a release into `main` only once the status `release gate` passed on its head ([ADR-1688](1688-the-merge-executor-decides-with-the-merge-assessment.md) section 3).
  It holds for every pull request, and no other base takes it.
- **It only adds a condition.**
  `main` still takes no `review1`, and `staging` takes no rule at all.
  `both` takes the rule of `main` back.
  A gate a ruleset requires holds whatever the setting says.
- **When it counts.**
  The hub's reader takes the rule into the facts of a head beside the state of the gate, so a change counts with the next build of these facts and not at once; the hub builds the facts of a candidate again within minutes, and a changed rule is never skipped as unchanged.
- **The value of 2026-12-27.**
  The migration writes `release_gate` for `main` of DFXswiss/packages.
  The three entries of the constant stayed until the [amendment of 2026-12-28](#amendment-2026-12-28-no-constant-names-a-release-gate).
- **Why not a ruleset of GitHub.**
  A required status on `main` of DFXswiss/packages would also refuse the version commit its stable release pushes there.
- Contract: `contracts/changes/ADR-1153-merge-rules.md`.

## Amendment (2026-12-28): no constant names a release gate

The decision of 2026-12-26 says that a rule about a repository is a setting.
The constant `inputs.DECLARED_GATES` still named `main` of agent, app and wallet-api, beside the setting that names packages since the amendment of 2026-12-27.

- **The constant is gone.**
  Migration `20261227235950_release_gates_of_the_constant` writes `release_gate` for `main` of the three repositories, also in place of a stored `both`, which had no effect beside the constant, so no release loses its gate.
  A repository the organization lists later has no gate until an admin sets it, as every other repository.
- **What changes for an admin.**
  `both` now takes the gate of these three back as well, as it does for every other repository.
  The approval of the platform's own release then names no missing release gate either ([ADR-1821](1821-one-step-production-release-of-dfxswiss-agent.md) section 12).
- **What is no rule about a repository.**
  Which pull request is the platform's own release is part of the signed release text of ADR-1821 (`agent_hub.release.text.governs`); `automerge.release_hold` now asks that text and keeps no second list.
- **What stays on the owner's list of #2951.**
  `declared.LAYOUTS` says in which files DFXswiss/app keeps its feature switches ([ADR-1276](1276-auto-merge-only-for-changes-that-alter-nothing-in-production.md), addendum of 2026-12-21).
  It only finds the class of a change, and while the hub merges by itself (`hub_self_merge`) no merge needs a class, so it is no condition of a merge.

## Amendment (2026-12-27): a recorded merge blocker holds every merge

Decision of the owner of 2026-12-27.
#3120 was merged at its head three minutes after its Review 2 had recorded a merge blocker there: where Review 2 follows the merge, the rules left out every Review 2, not only a missing one.

- **The rule.**
  A merge right after a clean Review 1 stays allowed while Review 2 still runs.
  As soon as any review has recorded a merge blocker at the head, that head is not merged; only a new head is.
  This holds for every merge of the hub, whoever asked for it, into every base.
- **Where Review 2 follows the merge**, only a Review 2 that is not there yet holds nothing (`agent_hub.automerge.conditions.review2_holds`).
  One with a merge blocker holds Ready and the merge, in the stored decision, auto-merge, the hub's own Ready, the Ready of a session and the approval gate.
- **Whoever reviewed.**
  A Review 2 of another model than the policy's still does not count as the clean one a merge needs, but its merge blocker holds (`agent_hub.automerge.review_columns`).
- **Read right before the write.**
  The merge executor reads the review records of exactly the pinned head once more, last before it writes, and at every look at a request that waits in GitHub's merge queue (`agent_hub.merging.executor`).
  Such a request ends `assessment_failed` with the blocker `merge_blockers`.
  A record that arrives in the moment between that read and GitHub's answer comes too late; its finding is repaired in a follow-up pull request like every finding after the merge.
- **What the platform says.**
  The notice of a merge claims a clean Review 1 and no recorded merge blocker, never a clean Review 2 that may not exist.
  `agent-hub evaluation self-merge` counts a blocker recorded before the merge of its head as `open_blockers` and exits 1.
- **No feature switch.**
  This fixes the enforcement of an existing rule.

## Amendment (2026-12-28): a person's own merge

[ADR-3726](3726-what-a-person-may-do-on-github-works-on-the-platform.md) (rule [E-102](../KONZEPT.md#e-102)) lets a person merge in the browser through their own GitHub account, as they could on GitHub's page.

- A missing review, a recorded merge blocker and a light check that failed, runs or is missing are conditions the person names; they no longer hold this one merge.
- The rule itself stays: such a merge waives neither Review 2 nor a fix.
  It counts as a merge outside the platform's own conditions, so the obligation of decision 4 opens for it as for a merge on GitHub's page.
- Every merge of the hub, of auto-merge and of a session keeps every condition above, "holds every merge" of 2026-12-27 included.

## Amendment (2026-12-30): an admin releases one pull request or one task

Decision of the owner of 2026-12-30.
The setting of 2026-12-26 speaks for a repository and base as a whole; an admin can now also say it for one pull request or for one task, without opening the repository for everything else.

- **What a release says, and the levels.**
  The rule, its values and the order of the levels stand in one place, `docs/a38.md`, "Which reviews Ready and a merge need".
  The command and the API take the values of a release as they stand there.
- **Why no level asks for both reviews.**
  A pull request is held back with auto-merge `off`, a hold or a draft already, so a second way would only add a contradiction between the levels.
  So their order changes no decision; it only says which release is named as the reason.
- **One pull request**: `hub.core_pull_merge_release`, one row per repository and number (migration `20261230231200_merge_release`).
  It holds for every later head of that pull request too.
- **One task**: `hub.task_merge_release`, one row per task.
  It holds for every pull request the task created or adopted, those of today and those of later, while the release stands.
  Such a link counts only from an operation of the task (`hub.core_pull_task`, `source` `operation`) that named the pull request by GitHub's ID, which only a creation and an adoption do; a link guessed from a title, or a task that only pushed, read, commented or reviewed, releases nothing.
  With several tasks one released task is enough; the oldest release is named.
- **Only the pull request it was given to** (amended 2027-01-01).
  The hub keeps one pull request per repository name and number, so after a repository was replaced under the same name another pull request has the number.
  A release never passes to it: every gate waits for Review 2 again, and the page shows no release.
  - Only GitHub's immutable IDs prove it, never a time or an author: a replacement can have the same author and the same second, and the end of an operation can arrive late.
    A missing ID on either side releases nothing.
  - The release of one pull request keeps the node ID of the one it was given to (migration `20270101234500_merge_release_identity`, `mergerules.released_to`) and holds only while the present one has that ID.
    While the hub holds no node ID of the pull request the write refuses the release with `409 conflict` and the reason `pull_unread`, since a row without it would never hold; the next read of GitHub brings the ID.
    Taking back is never refused for it.
    A row without an ID, from before that migration, releases nothing until an admin releases again; production held none.
  - A task's operation counts only when the ID it reported (`hub.core_pull_task.pull_id`) is the one the hub read of the present pull request (`hub.core_pull.github_id`, same migration, `mergerules.TASK_RELEASE`).
    A pull request the hub kept before that migration gets its ID with its next delivery or read; until then its task's release waits, and an admin can release the pull request itself.
  - Only a read of GitHub gives a kept pull request other IDs, never a webhook delivery (amended 2027-01-02, `pulls.handoff._same_pull`).
    A delivery of the replaced pull request can arrive after the new one was read, and neither GitHub's times nor the order of arrival tell the two apart, since a repository moved to the name can be the older one.
    So a delivery that names another ID, or that no ID proves to be of the same pull request, leaves the row without IDs, also where another field of it cannot be read and nothing else of it is written (`pulls.handoff.take_ids`).
    Every release stops holding at once, the stored level is asked for again after the commit, and the read queued with the delivery brings the IDs of the present pull request.
  - The database orders a read and a delivery, no clock of a process (migration `20270102060500_core_pull_identity_seq`).
    `hub.core_pull.identity_seq` grows under the lock of the row with every `pull_request` delivery that writes it, also one that leaves it without IDs again, and with every read that gives it other IDs.
    A read notes it before it asks GitHub (`store.identity_of`); where the row has another one when the answer comes, the read writes nothing and is queued again.
    `delivery_seq` is no such number: a read sets it to NULL, so after a delivery and a read the row would look as it did before both.
  - `hub.core_pull.unidentified_since` is the database's time of the delivery that first left the row without a node ID; further ones keep it, and the read that brings the ID clears it.
    A read no event asked for that ends such a time of at least `reader.QUEUED_SECONDS` logs one change the event path lost (`pulls_reconcile_lost`), whatever GitHub's own times say; a shorter one may still have its queued read on the way and logs nothing.
  - The orders the code holds (A is the pull request the row held, B the one that replaced it; each row is a test in `tests/platform/hub/pulls`, its name in the last column):

    | Order of events | What holds | Test |
    |---|---|---|
    | read begins, delivery of B, answer A | nothing written, read queued again | `before_the_answer` |
    | the row has no IDs; the relay takes its time, read begins, delivery of B with that earlier time, answer A | the same | `with_the_relay_s_earlier_time` |
    | read begins, delivery of A, answer A | the same | `of_the_same_pull_request` |
    | no row; read begins, delivery of B makes the row, answer A | the same | `that_makes_the_row` |
    | read begins, delivery of B or one without IDs, with another field that cannot be read, answer A | no IDs, the other fields as before, read queued again, which writes the IDs of B | `test_a_delivery_with_a_field_that_cannot_be_read_takes_the_ids_all_the_same`, `another`, `no_ids` |
    | the same, but the delivery is one of A | IDs of A stay, the answer is written | the same, `the_same` |
    | delivery of B with a later time than the read, read begins, answer B | IDs of B written | `test_a_read_that_began_after_a_delivery_writes_whatever_the_clocks_say` |
    | first read begins, delivery of B, second read begins and writes B, first read ends with A | IDs of B stay, first read queued again | `test_an_earlier_read_writes_nothing_after_a_delivery_and_a_later_read` |
    | delivery of B, its read waits, the reconciliation reads first | IDs of B, nothing logged, the queued read asks GitHub no more | `test_a_healthy_queued_read_the_reconciliation_beats_logs_nothing` |
    | the same after a hold of GitHub | the same, however long the hold was | `test_after_a_hold_the_queued_reads_have_their_time_again` |
    | delivery of B, its read is lost, the reconciliation reads | IDs of B, logged once, also beside a check of this second | `test_ids_a_lost_read_did_not_bring_are_logged_once` |
    | the same, and a second delivery during the reconciliation's read whose own read is lost too | read again, IDs of B, logged once | `both_lost` |
    | the same, but the second delivery's read comes first | nothing read again, nothing logged | `second_read_came` |
    | another event is lost, a delivery comes during the reconciliation's read, its read is lost | read again, logged once | `test_what_was_found_stays_until_the_read_that_writes_it` |
    | the same, and the read that is queued again fails | the next reconciliation reads it, logged once | the same, `failed` |
    | the pull request ended; older delivery of B, its read is lost, the reconciliation reads | IDs of B, logged once | `test_an_ended_pull_request_has_its_ids_read_again`, `read_lost` |
    | the same, but the queued read fails | the same | the same, `read_failed` |
    | the same, but the queued read comes | IDs of B, nothing read again, nothing logged | the same, `read_came` |
    | the same, but the queued read still waits | IDs of B, nothing logged | the same, `read_waits` |
    | delivery of B, its read waits; B is open where A ended, or ended where A is open; the reconciliation reads first | IDs and state of B, nothing logged | `test_a_waiting_read_is_no_loss_where_the_state_is_another_one` |

    The reconciliation reads the IDs of an ended pull request again only where a delivery took them (`unidentified_since`), with the rows it reads anyway and through the same bounded queue as every other read.
    One that ended before the hub kept IDs is not read for them.
- **Which pull requests.**
  Those of a listed, coordinated core repository, never a release pull request and never one into `staging` or `main`.
  The write refuses the others with `409 conflict` and the reason `not_core`, `release_pull` or `release_base`, and every decision asks again, so one retargeted there since waits for both reviews.
  A task takes its release whatever its pull requests are, since the limit is judged for each of them.
- **Who.**
  An admin of the organization by the hub's verified membership, as for the setting.
  A session of a task never sets or takes one back, also not for its own task or pull request and also not when its task is an admin's (`403 mode_needs_instruction`); there is no operation for it.
  An admin's local agent and hosted orchestrator act as that admin (ADR-1528).
- **Where.**
  On the page of the pull request and in the tab "Details" of the task, with `agent-platform pr merge-after --pr <pull> review1|inherit` and `agent-platform task merge-after --task <id> review1|inherit`, or with `PUT /v1/orgs/{org}/pulls/{owner}/{name}/{number}/merge-release` and `PUT /v1/tasks/{task}/merge-release`.
  Without a value both commands show what holds.
- **One reader decides.**
  `mergerules.FACT` answers for the three levels together, and every gate reads it live: the stored decision, auto-merge, the merge executor's last check, the hub's own Ready, the Ready a session asks for, the coordinator and the approval gate.
  So a release counts with the next decision, and one taken back before the merge restores the wait at once.
  The merge executor asks the same fact again right before every send of the merge, also before the one after a `401`, and at each look at a pull request in GitHub's merge queue (`merging.executor._follow_gone`, column `hub.merge_request.review2_follows`).
  Where no level lets Review 2 follow any more, a release taken back as well as a setting changed to `both`, it sends nothing, takes the pull request out of the merge queue and puts the request back to `queued` with the reason `review_rule_changed`; its next claim assesses the head again.
  A merge that happened stays, also when the take back came after the send; its Review 2 and the obligation of decision 4 stay too.
  As for the setting, it acts only while the hub merges by itself (`hub_self_merge`), and a head the approval gate judged before is judged again on the pull request's next event or on its hourly pass.
- **Visible.**
  The two pages, `pr show` and the tree of the merge conditions name the level, the person and the time.
  Both cards follow a change live, by the frame `pulls` of the organization and again after a reconnect.
  No request works out what they show ([KONZEPT E-101](../KONZEPT.md#e-101)).
  The page of the pull request reads the level from `hub.core_pull_merge_after` (migration `20261231233800_merge_after_stored`).
  The save of a pull request's own release writes it in its transaction.
  Every other event that may change it - a task's release, the setting, a person of the merge owners, a new, reopened or retargeted pull request, a task's new link, a change of the core repositories or of whose work the head is - wakes the job `automerge.merge_after` after its commit (`automerge.asked` names each one).
  The job stores the pull requests concerned at once, in bounded pages outside the request, and only then sends the frame `pulls`, so a page that reads on the frame finds the new level ([KONZEPT E-105](../KONZEPT.md#e-105)).
  When more is asked for than its queue keeps, the job goes through every pull request in bounded pages: where a release was asked for, first those of every release (`asked.RELEASES`), then every open one, and last every one that ended (`asked.ENDED`), since a single ask can concern a closed one whose level nothing else would store again.
  The ended ones are by far the most, so each page of them (`mergestore.PAGE`, 50 pull requests) is an ask of its own: its frames go out after its commit, and the rest goes to the end of the queue.
  So what is asked for during that walk waits for one page of it at most, and for what was asked for before it.
  It asks the job `evaluation.decide` for a new decision of each, and that job's queue drops no name either: when more is asked for than it keeps, its next pass, begun at once, decides every open pull request and every ended one whose decision is still shown again (`decide.again`).
  A failure in that job loses nothing either: what the committed decisions owe the pages and the job `evaluation.hold` is sent all the same, and a named pull request it could not decide, or whose decision it could not end, is decided again a few seconds later (`decide.RETRY_SECONDS`).
  A look at the ageing views that failed is repeated within the same time, and what it had found before is decided all the same.
  Where more names come or more decisions fail than it keeps (`decide.ASKED_MAX`), a pass over every pull request stands for them, in these orders, each with its test in `tests/platform/hub/evaluation/test_decide.py`:

  | Order of events | When the pass over all begins | Test |
  |---|---|---|
  | events name more than are kept | at once | `test_more_names_than_are_kept_begin_a_pass_over_every_pull_request` |
  | more decisions fail than are kept, once | after `RETRY_SECONDS`, whatever events come meanwhile; nothing is left after it | `test_more_failures_than_are_kept_begin_their_walk_at_the_time_of_the_retry`, `once` |
  | the same, and they fail every time | once per `RETRY_SECONDS`, and the worker is free between them | the same, `every time` |
  | the same, and the read of the batch fails before that pass over all, once or every time | `RETRY_SECONDS` later, or with the next event; never at once | `test_the_walk_for_failures_is_tried_again_when_the_batch_cannot_be_read` |
  | more decisions failed than are kept, then events name more than are kept | at once for the events, and again at the time of the failures | `test_more_names_of_events_than_are_kept_wait_for_no_retry` |
  | events name more than are kept while a sweep decides what a look found | with the next sweep; what the sweep committed is told, and what failed keeps its own time | `test_a_tail_that_leaves_for_a_walk_tells_and_keeps_what_it_owes` |

  The job `coordinator.next_steps` works every open one out again every few seconds, only as the safety net for a wake a restart lost.
  The stored decision keeps the level, the person and the time of the release it was taken with (`release` in `hub.core_pull_decision.rules`), and the tree names that one.
  So an old decision is never shown beside another admin or another release; a later one shows with the next decision, which every change of a release orders: the job `evaluation.decide` begins its pass at once and not with its timer.
  A reader who may not read the workgroup of the released task sees the release without the task's ID.
- **Kept.**
  Each change is the audit row `pr.merge_release` or `task.merge_release` with the person and the values before and after, the replaced row stays in `hub.row_history` (E-66), and the same value again changes nothing.
  No change waits for the audit lock: while another transaction holds it, the row waits in `hub.audit_read_wait`, whose check admits it since migration `20261231233800_merge_after_stored`.
- **No feature switch.**
  Without a release nothing changes.
- Contract: `contracts/changes/MERGE-RELEASES.md`.
