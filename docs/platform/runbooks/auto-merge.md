# Auto-merge: the hub merges the finished pull requests of an admin

[ADR-695](../adr/695-auto-merge-per-task-and-pull-request.md) (KONZEPT E-60, accepted by the owner on 2026-12-11).
The platform merges a pull request with auto-merge into an allowed base once every condition of ADR-695 §3 holds on
exactly its current head; the hub decides on its own facts, and only the hub's merge executor writes the merge, with the
hub's one merge writer ([ADR-1660](../adr/1660-merge-requests-merge-grants-and-one-merge-executor.md) sections 3 and 5).
Since WP-29a (2026-12-21, RG-04, [ADR-1932](../adr/1932-the-minimum-runner-version-rises-for-vm-operation-only.md)) no device merges: the hub orders no device to merge, and a runner records an attempt an older hub still orders `outdated` without any GitHub write.
The hub hands an attempt to its executor while it runs it with the shared provider of DFX Agent's one App and `merge_criteria_hub` on and keeps the workgroups' own merge constraints (ADR-1316 D-7).
It does so for a link whose workgroup is judged (`mergepolicy.constraints.judged`: kept constraints of its newest settings event, undisputed, without passed verdicts and without separate duties) and whose organization the merge writer can write for now (`merging.policy.hand_over_orgs`: the shared provider's organization while it is ready).
Every other link whose conditions all hold waits with the reason why and is decided again at its next report (section "Faults"), or by the hub itself (below).
Since ADR-695 §10 point 9 (2026-12-22, #2083) the hub also decides a link whose pull request its own records show finished without a report: right after a facts build that finds it finished, and in its job `automerge.hub_decide` every few seconds (`agent_hub.automerge.hubdecide`).
It keeps such a decision only when it handed an attempt to the executor; the wait reasons, the Ready of a draft (until WP-29b, #1939), the start of the light checks and the notices to the task stay with the device's report.
Its audit rows `pr.auto_merge` name the actor `hub`.
Since ADR-2939 (2026-12-26) the job `pulls.ready` builds the facts a merge waits for as soon as a delivery or a review record changed the pull request, and decides it right after the build.
The jobs `prflow.ready` and `merging.execute` then begin at once, so the merge starts within 5 seconds after its last condition; the log line `pulls.ready built=…` names the builds of a pass.
Since [ADR-3487](../adr/3487-a-finished-pull-request-is-decided-at-once.md) (2026-12-27) a Ready that changed nothing else keeps the facts of its head, and the reader's job `pulls.read` also decides right after each build.
While GitHub still computes whether it can merge, the pull request is read again and no merge is decided.
`executor_unavailable`: the hub hands nothing over or the writer cannot write for the organization (also while the provider is not ready: no key yet, a failed delivery, a refusal).
`out_of_scope`: the repository is outside the organization's authorized scope.
`constraints_unjudged`: the workgroup has no kept constraints, stale or disputed ones, or constraints that ask for passed verdicts or separate duties.
A handed link whose workgroup stops being judged, or whose organization the merge writer can no longer write for, is stopped at its next report: a request never written (`queued`, not in a merge queue, no attempt) is cancelled (`outdated`, nothing counted against the head), and the link then waits with its reason.
A request written already is only marked for the executor, and its link stays `merging` until the executor lets it go or GitHub reports the merge from its queue; for an organization the writer can no longer write for, the executor claims nothing of it until the provider is ready for that organization again.
Before an operator switches `merge_executor` off or the shared provider is taken away, the executor's live requests of auto-merge are drained: no request of origin `auto_merge` or `merge_order` is `queued` or `running` any more (`GET /v1/workgroups/{wg}/merge-requests`).
A request written already (running, in a base's merge queue, or queued again after an unclear write) is let go only by the executor, and its link stays `merging` until the executor runs again with a writer for its organization.
The order: first `merge_criteria_hub` off, which ends the hand-over in every process, so no report hands a new attempt over and each report stops its handed request; then wait until the still running executor has let every marked request go; only then `merge_executor` off or the shared provider away.
From then on every finished link waits `executor_unavailable` and nothing merges automatically, since no device takes over; a person merges what cannot wait, and switching the executor on again lets the links merge within seconds by the hub's own decision (`automerge.hub_decide`) or at their next report.
Agent CI's merge gate (spec 16 §18.1 step 7) holds an automatic merge only for a repository the hub declares in `agent_hub.automerge.hubfacts.MERGE_GATE`, with the account whose statuses count: the hub's facts of a head the gate holds carry `checks` `failure`, and the executor refuses it.
A device's `merge_gate` of `ci/area.json` holds no merge of the executor: on develop before WP-29a the executor already merged without agent CI's gate (the links auto-merge handed over since #1689, and `github.merge` since #1905, apart from the session device's own pre-check), and only the links that went to a device were gated there.
WP-29a widens nothing: those links now wait instead of going to a device.
An operator closes the gap by naming every repository a device's `merge_gate` lists in `MERGE_GATE` by a reviewed change.
Since the owner decision of 2026-12-14 (ADR-695, "Owner decision of 2026-12-14: merge by default") it is on by default: the hub merges every finished pull request into `develop` without a setting or a mode, since ADR-1276 only one whose head is in a class (section "Only changes that alter nothing in production").
Since the owner decision of 2026-12-26 it merges only the pull requests of an admin by itself; every other one waits for an admin's merge order or a person's merge.
The classes are tests only, a bug fix, and a feature behind a switch that stays off on staging and production.
Only the merge account (steps 1 to 3) is needed; until it is named, nothing merges and every pull request shows `no_merge_account`.
Every step below fails closed: the pull request shows why it waits ("Auto-merge: waiting - <reason>").

## What the owner does once

1. **Create the merge account (D4).**
   A GitHub identity of the organization that is used for nothing else, so that
   author, reviewer and merger stay apart: a second GitHub App of the GitHub organization (preferred, ADR-681) with the
   repository permissions `Contents: write`, `Pull requests: write` and `Actions: write` (the start of the CI gate
   `ci-after-review-1.yml` for a finished head without light checks), read access to `Checks`, `Commit statuses` and
   `Issues` (the facts it reads: check runs, statuses, review comments, workflow runs; the rules of a branch and the
   merge settings read with `Metadata`), and nothing else
   (no `Workflows`: a pull request
   that changes a workflow is a protected path and stays with a person), installed on the repositories that may be
   auto-merged - or a dedicated machine user with write access to them.
   Never the platform App that opens the pull
   requests and never a person's account.
2. **Register it on agent.dfx.swiss** as a company account of the organization (organization settings, GitHub
   accounts; ADR-681).
   Note its identity ID (`agent-platform` lists it with the organization's GitHub accounts).
3. **Let it merge into `develop` only.**
   In the repository's rulesets, allow the merge account to merge pull requests
   into `develop` under the rules its rulesets hold (pull request, no deletion, no force push).
   Give it no bypass.
   Auto-merge itself takes the A38 guard's status, or, in a repository in `a38.guard_removed` of the approval policy,
   which runs no guard, the gate's `agent/approval` from the App `check_app_id` (ADR-871 second addendum of 2026-12-11).
   The merge method follows the rulesets: the device reads the methods a base allows and the hub orders a merge commit when allowed, else a squash (DFXswiss/agent: a squash).
   Keep `staging` and `main` merged by people: the merge account must not be able to bypass their rules.
   A
   rule that requires a person's approving review on `develop` makes every automatic merge fail with "refused"
   (GitHub `405`); after three refusals of one head the pull request shows `stopped` until a person sets the link again or a new head comes.
4. **Optionally name the bases and extra protected paths** in the trusted `.github/pr-guard.json` on the default branch
   (a protected path itself, so a person merges that change):

   ```json
   "auto_merge": { "bases": ["develop"], "protected_paths": ["scripts/release/**"] }
   ```

   Without the key the base is `develop`.
   `staging`, `main`, the default branch when it is a release branch, every base
   of a release rule and every base in `a38.exclude` are never a base, whatever the file says.
5. **Name the merge account for the workgroup** (an admin of the organization; the switch is on by default and is the emergency stop): in the web, the workgroup's settings, "Auto-merge" (the
   switch and the merge account), or

   ```sh
   agent-platform wg auto-merge --wg <workgroup> --on --identity <identity id>
   ```

   `agent-platform wg auto-merge --wg <workgroup>` shows the setting.
   `--off` stops every auto-merge of the workgroup at
   once; the settings of tasks and pull requests stay.

## Per task and per pull request (a person)

Every pull request is a candidate by default; these settings matter only for the opt-out (`off`) and the extra conditions.

- With the task: `agent-platform task create ... --auto-merge` (the same as `--mode auto_merge`), or the mode
  "Auto-merge" in the web's task form.
  Later: `agent-platform task mode on --task <task> --mode auto_merge`, or the
  task's page.
  A session may only switch it off.
- One pull request: `agent-platform pr auto-merge --task <task> --pr <owner/name#n | address | n> on|off|inherit` (optional extra conditions,
  decision D1: `--approvals N`, `--check <name>` repeatable, `--quiet-minutes M`), or the pull request on the task's
  page.
  The pull request's setting wins over the task's mode.

## Markdown-only and tests-only pull requests (per repository)

ADR-695, addendum of 2026-12-14: the classes of the trusted `.github/auto-merge.json` named a pull request whose every changed file is Markdown, or whose every changed file is a test file.
Since the owner decision of the same day ("merge by default") every pull request is a candidate, and since ADR-1276 only a head in a class merges; the class is recorded in the audit (`change_class`); since WP-29a no device merges, so no merge comment names it.
The conditions of ADR-695 §3 stay the same.

```json
{
  "schema": "auto-merge/v1",
  "classes": {
    "markdown": { "paths": ["**/*.md"], "except": ["CHANGELOG.md"] },
    "tests": { "paths": ["**/*.spec.ts", "**/__tests__/**"], "except": ["**/jest.config.*"] }
  }
}
```

- `paths` (1-64) and `except` (0-64) are globs as in `.gitignore`; a class takes a path that one of its `paths` matches
  and none of its `except` matches, and `markdown` takes only `.md` files.
- The class of a pull request is decided from its full list of changed paths at the current head: every path - both
  paths of a rename, the path of a deletion - must be taken by the same class; a mixed pull request, an empty one and
  one whose list GitHub may have cut are in no class.
- Write the test patterns from the repository's real conventions; leave out test configuration (`jest.config.*`,
  `playwright.config.*`, `pytest.ini`, `conftest.py`, setup files), test workflows and anything that ships.
- Leave out every test file that holds the register of a rule's exceptions (an allowlist, an exemption list) or pins CI, workflow, release or gate configuration: changing it changes the rule.
  A new such test joins the `except` list in the same pull request.
- Prefer listing the folders a class may take over listing exceptions: a document nobody listed, also a new one, then
  stays with a person.
- Leave out every Markdown file a push deploys or publishes (a handbook, a package's README, legal texts) and every
  document that sets rules (contribution and review rules, decisions, policies, specifications).
- The file is a protected path: a person merges every change of it.
  A key the file does not know makes the whole file no classes (fail closed).
- The pull request's link on the task shows the first missing condition, in a class or not (in no class `not_eligible`, ADR-1276 below).
  The task's audit rows `pr.auto_merge` carry `change_class`; since WP-29a no merge comment is posted (no device merges).
- A pull request set `off` is never merged.

## Only changes that alter nothing in production (ADR-1276)

[ADR-1276](../adr/1276-auto-merge-only-for-changes-that-alter-nothing-in-production.md) (owner's rule of 2026-12-15, corrected by the owner on 2026-12-16): every automatic merge needs a head in a class, also for a pull request set `on` or a task with the mode.
The classes are `tests` (with the Markdown records of `markdown`) of the trusted `.github/auto-merge.json`, which the paths decide, and `bugfix` and `feature_off`, which the pull request declares, Review 1 and Review 2 confirm, and the hub checks on mechanical facts (`agent_hub.automerge.declared`).
The hub never judges the kind of a change.
A head in no class waits `not_eligible`, and the pull request shows why ("Auto-merge: waiting - not_eligible: <reason>"); the task's session is not told of it.
- The declaration stands in the pull request's text, best inside `<details>`: exactly one class in lines `Auto-merge class: bugfix` or `Auto-merge class: feature_off`, and for `feature_off` one line `Feature flag: <name>` per switch of `src/agent_hub/features.json`.
- The counted Review 1 and Review 2 comment of the head each hold one line `Auto-merge class confirmed: <class>` with the declared class, outside the machine block.
  While `records_decide` is on, no comment counts: the counted Review 1 and Review 2 record of exactly the head (or the reviews a visually carried head keeps) each name the declared class in `automerge_class`, which a review gives only when the text declares a class and it confirms it.
  A record without a class confirms none, and the pull request waits `not_eligible: class_unconfirmed` (`agent_hub.automerge.review_columns`).
- Both declared classes change no CI, deploy, image, dependency or lock file and no migration; a bug fix also changes neither `src/agent_hub/features.json` nor a contract.
- `bugfix`: at least one changed test of the class `tests` and one changed file beside the tests; that the test fails without the fix is judged by both reviews.
- `feature_off`: every named switch exists, no value of `stg` or `prd` in `src/agent_hub/features.json` changes against the merge base, and every named switch is off for `stg` and `prd` at the head.
- A pull request that switches a feature on (or off) for staging or production is in no class: a person merges it.
- DFXswiss/app (ADR-1276 addendum of 2026-12-21, a constant of the hub, never a file of the repository): a switch is a camelCase name of `src/config/feature-flags.ts`.
  The values of `stg` and `prd` are `src/config/features/stg.json` and `prd.json`, which must read as objects of booleans without a repeated key and name the same switches.
  `feature-flags.ts` may change only inside its list `FEATURE_FLAG_NAMES`, and no other file `src/config/feature-flags*` (or below `src/config/feature-flags/`) and nothing below `src/config/features/` but its `.json` files may change, since the build would resolve such a file in their place; these rules hold without case (a macOS build reads `Prd.json` as `prd.json`).
  Neither declared class changes a file of `scripts/`, a `.env*` file or a file at the top of the repository other than Markdown (the build and its configuration, `config-overrides.js` among them), and a bug fix changes no file of `src/config/features/` and not `feature-flags.ts`.
  Every other repository keeps `src/agent_hub/features.json`.
- The hub builds the facts of every candidate again at least every 5 minutes and after each new review comment, so a waiting pull request is decided without a new push once its text declares the class and both reviews of its head confirm it.
- The hub builds the class of every candidate's head itself (ADR-1316 P5, ADR-1276 addendum of 2026-12-16), also for a pull request set `on` or of a task with the mode; the device reads no class any more.
- The hub neither marks a draft in no class ready nor starts its light checks (`not_eligible` comes before both): the authoring session marks it ready itself once the reviews Ready needs (`docs/a38.md`, "Which reviews Ready and a merge need") name its head (ADR-1905).
  Its light checks start with the label `ci` after the Review 1 comment or by hand (`gh workflow run ci-after-review-1.yml -f pr=<n>`), and the session asks the hub to merge it (`github.merge`) under its task owner's merge grant.
- The hub merges by itself, and takes out of draft for that, only a pull request that a task of an admin of the organization created (the owner's decision of 2026-12-26, ADR-695, addendum of that day); every other one waits `not_admin` for a person.
- A merge owner's pull request (ADR-695, addendum of 2026-12-28) waits for neither `not_admin`, `not_eligible` nor `protected_path`; in a core repository also without a link to a task: the hub's sweep decides a link-less one in the organization's default workgroup (merge request origin `owner`); why it waits is the audit row `pr.merge_held` with `target_kind` `pull`.
  Its reasons `attempts_exhausted` (three Readies of the head ended) and `ready_final` (a Ready was written, but the hub still reads a draft and recorded no change back to it) mean that the hub marks the head ready no more: mark the pull request ready by hand.
  It waits for `rules_mixed` and `rules_release` like every other one (ADR-4767).
- A pull request whose rules documents an admin of the repository released waits for neither `not_admin` nor `not_eligible` at exactly that head, whoever's task created it (ADR-4767).
  The sweep asks once per head; after a refusal whose reason passes (`policy_changed`, `assessment_unavailable`, `assessment_failed`, `switch_off`) it asks again, at most three requests per head.
  A request that gave way to a person's (`superseded`) counts as none: once the person's request ended without the merge and says nothing about the head (`grant_revoked`), it asks again.
  The keys are `owner-<hash of repository, number and head>-<attempt>`, so two pull requests with the same head each get their own; a locked queue of the executor (`busy`) waits for the hub, the next pass asks again.
  After a merge, a cancel or a refusal of exactly the head (`unlinked.LASTING`, the set `store.HEAD_REFUSALS`: `github_refused`, `workflows_permission_missing`, `stale_head`, `base_mismatch`, `not_open`, and the workgroup's criteria `branch_protected`, `checks_not_green`, `approvals_missing`) a person merges it, or a new push starts over.
  The ends of a base merge belong to the set too: `base_rounds`, `base_unwritable`, `base_unverified`, `base_refused`, `base_unknown`, `base_occupied`, `base_unsent` and `base_lost`.
  So does `merge_check_red`, the red light checks of a merge result; its audit row `pr.merge_request` names the run in `check_run`.
  When every request stays queued with `merge_check`, look at the two lists of develop: a row that is too old, or will be within 45 minutes, holds them all until the pull request that renews it is merged.
  Why GitHub refused it shows the request's audit row `pr.merge_request` (`GET /v1/orgs/{org}/audit` with `action=pr.merge_request` and `target` the request): `github_status` is GitHub's HTTP status, `github_cause` the class of its words (ADR-1660 section 4, addendum of 2026-12-29); `workflows` names that permission as missing, `silent` an answer without a message, `other` words of no class.
  A push, rebase or conflict fix of a task of anybody else (`hub.core_pull_task` roles `pushed`, `rebased`, `resolved_conflicts`, `adopted`, `created`) makes the pull request nobody's: it waits as before.
  Since the addendum of 2026-12-29 the exemption holds only while the hub's own record proves that every commit of the head besides the default branch was made by the owner's tasks.
  In a core repository those are the rows of `hub.core_head_write`, kept from the `succeeded` transition of a push with its boundary commits (`boundaries`) and the default branch's head its walk passed over (`base_sha`).
  The head and, recursively, every boundary must have a row with boundaries whose `base_sha` a kept answer of GitHub names contained in the default branch, with the chain of confirmed tips unbroken since and no sign suspending the answers (`hub.core_default_answer`, ADR-695 addendum of 2026-12-30).
  Every such row must be of a task of the owner, and none of a task of anybody else may name the branch since two days before the pull request was opened.
  `SELECT hub.core_head_chain(<repo_id>, <branch>, <head_sha>)` names the tasks of the proof, null for a break.
  `SELECT task_id, head_sha, boundaries, base_sha, at FROM hub.core_head_write WHERE repo_id = <repo> AND head_sha = <sha>` shows a head's rows.
  `SELECT github_id, default_branch, ancestry_read_at, ancestry_github_id, ancestry_branch, ancestry_tip, ancestry_doubt_at, ancestry_void_at, hub.core_default_since(id) FROM hub.core_repo WHERE id = <repo>` shows the newest kept read, the newest sign, the newest break and from when an answer counts (infinity: none counts).
  `SELECT base, wanted_at, named_at, number, asked_at, contained_at, due_at FROM hub.core_default_answer WHERE repo_id = <repo> AND base = <sha>` shows the answer of one base; it counts while `contained_at` is later than `hub.core_default_since`, and a base without a valid answer is asked again from `due_at` on (never asked: by `named_at`, the turn of the longest wait).
  Nothing counts while `ancestry_github_id` and `ancestry_branch` are not the repository's `github_id` and `default_branch`.
  A sign suspends the answers and deletes none: a forced, deleted or created push of the default branch, a push of another GitHub ID, a row in doubt of the hub of before during the rollout, a read that broke the chain.
  The reader's pass and every pass of the hub's decision set a sign too once the newest kept read is older than ten minutes (`heads.MAX_AGE_S`, reads that cannot tell or a reader that stands still).
  The executor sets that sign itself right before it writes a merge on the exemption (`owners.holds`), so it writes none while that read is older.
  A read breaks the chain, and voids every answer before for good, when it named another default branch or GitHub ID or the tip it asked is no longer in the tip it found.
  A push `hub.gh_delivery_gap` names the hub never stored is a sign too when it is of the repository's GitHub ID or of none; a gap of another ID and a plain push are none.
  Wait for the next reads of the repository, each at the latest with the next `reconcile_seconds`: after a sign the first read that begins a minute later and finds the kept tip in the tip it found gives every answer back; after a break the read after it answers the bases again; nothing is to be done by hand.
  A read asks at most 16 bases besides the tip, never one with a valid answer, those of open pull requests before those of pushes alone: a proof with 200 bases has all its answers after 13 reads, and after at least 50 where GitHub takes no commit as `headRef` (at most 4 REST compares a read).
  Of the open pull requests the lowest are completed first, and one whose bases do not fit beside theirs in the 4000 answers of a repository waits until a lower one is merged or closed.
  The break is a head or boundary without such a row: none at all, none with boundaries, or only rows without `base_sha` or with a `base_sha` that has no valid answer yet.
  `hub.core_default_head` is no longer read; only the hub of before writes it during the rollout.
  The owner's task's next push heals a lost report, a repeated push, a runner from before and a pull request open at the rollout; a commit nobody of the owner made, also a merge somebody makes with GitHub's "Update branch", keeps the pull request under the rules of everybody else (usually `protected_path`) while the branch carries it.
  The hub's own base merge has a row of its own once the hub proved it (`agent_hub.automerge.takenin`): its `operation_id` is the ID of the row of `hub.base_take`.
  Without that row the next push of the owner's task heals it as well.
  A request without a link stops `link_conditions` while a link of the pull request still has conditions of its own, also after its task ended, and `link_opened` when a link auto-merge would take is open again: that link then decides.
  A request whose assessment lifted the exemption goes back to `queued` with `owner_changed` when the owner's row ends, the person is no admin any more or the present head lost its proof before the write, also from GitHub's merge queue; it is assessed again under the rules of everybody else.
  A request assessed to merge before its Review 2 goes back the same way with `review_rule_changed` when an admin takes the release back or sets the merge setting to `both` before the merge is sent; nothing is to be repaired, and it merges once Review 2 is there.
  Outside the core repositories the exemption never holds: the hub keeps no record of the heads a branch had there, so the owner's pull requests follow the rules of everybody else.
  Read and change the owners with `agent-platform repo merge-owner list --org <org_id>` and `repo merge-owner set --org <org_id> --person <person_id> --merges on|off` (admins only; each change is the audit row `org.merge_owner`); a name whose person is no active admin counts nothing (`counts` false).
  To hold one of their pull requests, set it `off` or use the draft hold or the freeze; a fork and a release base stay with a person.
- While the hub's switch `hub_self_merge` is on, no head waits `not_eligible`: the class is information only, and the hub takes an admin's finished draft out of draft itself (`docs/pull-request-lifecycle.md`, "The hub merges by itself").
  An admin's finished draft that stays a draft then has `off`, a person's draft hold or another reason its page names; a session still at work holds nothing.
  Which reviews Ready and the merge need is in `docs/a38.md`, "Which reviews Ready and a merge need", alone.
  A merge request whose head got a merge blocker after its assessment ends `assessment_failed` with the blocker `merge_blockers`.
  An admin of the organization reads and changes the setting on the page "When the hub merges" (`/o/:org/settings/merge-rules`) or with `agent-platform repo merge-rule list --org <org_id>` and `repo merge-rule set --org <org_id> --repo <owner/name> --merge-after review1|both [--pulls all|admins] [--repair-ignores on|off] [--verified-rows on|off] [--database-notice on|off] [--merge-result on|off]`.
  It counts with the hub's next decision, needs no deploy, and each change is the audit row `org.merge_rule` with the values before and after.
  For one pull request or one task an admin releases the same with `agent-platform pr merge-after --pr <owner/name>#<n> review1` or `agent-platform task merge-after --task <task_id> review1`, and takes it back with `inherit` (ADR-1153, amendment of 2026-12-30).
  Without a value both show what holds, on which level, who set it and when; the audit rows are `pr.merge_release` and `task.merge_release`.
  A release is refused with `not_core`, `release_pull` or `release_base` where it cannot hold.
  With `--repair-ignores on` a pull request that ignores a test run merges only when the entry names the repair task or the overrun of a time bound ([ADR-3374](../adr/3374-a-new-ignore-of-a-test-row-names-its-repair-task.md)); that value counts with the next build of the pull request's facts.
  With `--verified-rows on` no head of the repository, whatever its base, is Ready or merged until its light workflow named a green verdict on its heavy test rows ([ADR-3478](../adr/3478-review-1-then-the-light-checks-then-the-heavy-runs.md)); that value counts with the next build too.
  Set it only for a repository whose light workflow names that verdict in an annotation, as `platform-pr-check.yml` of DFXswiss/agent does; elsewhere every head would wait for it without an end.
  Where a head stays unjudged after several re-runs, only one new run of that workflow ends it: a person with write access starts it on GitHub (Actions, the workflow, "Run workflow" at the branch).
  In DFXswiss/agent that person enters the full SHA of the head in the input `head`, which the form requires.
  A session cannot; it brings the moved base in with a clean merge instead, and the hub starts the workflow at the new head.
  With `--database-notice on` the hub judges the database change notice of a pull request into that base itself and holds a head whose text lacks the line; a pull request into another base of that repository passes it ([ADR-3826](../adr/3826-the-hub-judges-the-database-change-notice.md), amendment of 2026-12-28); it counts with the next build of the facts as well.
  With `--merge-result on` the hub merges one of its own requests into that base only once the light checks were green on the merge result ([ADR-1660](../adr/1660-merge-requests-merge-grants-and-one-merge-executor.md) section 4, "The merge result is checked"); a request waits for that with `merge_check`.
  It counts with the next decision, `off` too: the requests that wait for the check then go on without it within seconds.
  It is refused for `main` and for a repository without a light workflow the hub starts (`agent_hub.coordinator.light`), and a merge a person asks for is never held by it.
  For `main` the setting only adds a condition: with `--base main --merge-after release_gate` the hub merges a release only once the status `release gate` passed on its head, from the next build of its facts on, and `both` takes that back (ADR-1153, amendment of 2026-12-27).
  The check run `agent/approval` a device wrote on a head before the change is judged again on that pull request's next event or within an hour.
  Marking it ready needs the organization's coordinator-role writer (`ready_writer_unavailable` below); without one every finished draft stays a draft.
- Before the switch `hub_self_merge` goes on, the evidence report of DFXswiss/agent#2556 (`agent-hub evaluation self-merge --days 3`, hub environment, read only) prints from the stored decisions which heads the hub would have merged by itself and what happened to them; it exits 1 when one of them has an open merge blocker.
  Where Review 2 follows the merge, a missing Review 2 holds no head back in this report, and merge blockers it recorded after the merge are counted apart as `review2_blockers`, without the exit code 1; one recorded before the merge of its head is an `open_blockers`.
- A web client or agent tool before ADR-1276 does not list a link that waits `not_eligible`; update the client.

## Merge orders of a person (ADR-1433)

[ADR-1433](../adr/1433-merging-is-the-hubs-work-merge-orders-of-a-person.md) (owner's rule of 2026-12-16): merging is the hub's work.
Since [ADR-1905](../adr/1905-an-authorized-agent-marks-ready-and-asks-the-hub-to-merge.md) an authorized agent, a session included, asks the hub's executor for a merge as its person; nothing but the executor merges.
An admin of the organization sets a merge order centrally: merge every pull request of the tasks of one person in one repository into `develop`, opened until an optional end.

```sh
agent-platform wg merge-orders --wg <workgroup> --person <user id> --repo <owner>/<name> [--until <time>]
agent-platform wg merge-orders --wg <workgroup>                # every open order and the newest ended ones
agent-platform wg merge-orders --wg <workgroup> --end <order>  # end one; it stays listed
```

- The hub merges every covered pull request without a class, once every mechanical condition holds: the reviews a merge needs (`docs/a38.md`, "Which reviews Ready and a merge need"), every check green, no conflict, no draft, no fork, no release, no protected path, no rules documents mixed with other files or without their own release (ADR-4767), a merge method GitHub allows.
- The hub judges no kind of change for an order; a covered pull request shows the order on its link (`merge_order`), and every `pr.auto_merge` row of it names the order in place of the class.
- A pull request set `off` is never merged, and the workgroup switch stays the emergency stop.
- `staging` and `main` are never the base of an order.
- An order covers only pull requests the hub keeps itself (a repository its reader reads, ADR-1137); an order for another repository is accepted but covers nothing.
- A session never sets or ends an order (`403 mode_needs_instruction`), and the hub refuses every `github.merge` of a session with `rights_denied`.
- The hub's merge executor carries out a covered pull request's merge like any other auto-merge (ADR-1660); no device merges it (WP-29a), and while the executor cannot take it the link waits with one of the reasons of section "Faults".

## What the task is told

The hub's answer tells the device what to tell the task's live session, and the device writes the notice (the hub never sees it):

- `merged`: "The hub merged pull request <repo>#<n> at head <sha>", once the hub took the merge;
- `refused` with GitHub's code, and `stopped` after three refusals of one head (a refusal for the missing permission `workflows` counts none: the head is ordered again once a newer verification shows the grant);
- the reason that holds a head whose needed reviews are clean: a red check, a red guard (named by its source: the guard's status `A38 / report`, or the gate's `agent/approval` where the guard is removed), the migration status, a conflict, a review requesting changes, the pull request text, the merge criteria, a protected path, mixed or unreleased rules documents, or no allowed merge method;
- `checks_unread` in place of a red check or the gate's red verdict while the hub could not read all checks or workflow runs of the head and nothing it did read is a failure: it does not know whether a check is red, reads again by itself, and the session looks at the checks.
  It is told at most once per head and never after a red check or guard was told for it; a failure found later is still told.
  A gate verdict whose own text names a reason no check explains, such as a head two open pull requests share, is told as the red guard.
  The link shows `checks` or `guard` meanwhile, and a runner without `notice.checks_unread` is told these;
- `readied` once the hub had a finished draft marked ready - since WP-29b (ADR-1939) with its own writer, only where
  it cannot write for the organization by the order of before to a runner of version 7 or later without `ready.hub`
  (a runner below 7 or of an unknown version gets no `ready` order, ADR-1932 amendment of 2026-12-22 point 3) -, and
  `not_ready` when
  the hub's own Ready of the head ended without the write (`merge_outdated` when the pull request or the hub's facts
  no longer allowed it, else `upstream_error`; the hub wants it again on its next report, at most three hub Ready
  intents per head - one that failed for a reason that passes by itself is not counted and is wanted again after a
  growing wait -, and the third failure is told with the reason `stopped`: a person marks it ready or pushes a new
  head), or with the reason `ready_writer_unavailable` once per head where the hub has no writer for the organization
  and the device writes no Ready (a person marks it ready; the hub writes it itself once it has the writer; for a
  runner below 7, which would word it as its own failed call, it is only audited, not told); the
  hub's writer is the organization's pull request lifecycle writer of the coordinator role, never the merge
  executor's `merge` token; `not_ready` with the reason `ready_reverted` once when a push during the hub's Ready made
  a newer, unreviewed head ready and the hub set it back to draft (ADR-1939 section 2);
  the device's own notices of a call that failed: the repository has no CI gate (`no_workflow`), or the start of the light checks failed otherwise (`dispatch_failed`); a runner before WP-29b still adds its own `not_ready` and `ready_refused` for a `ready` order it carried out.

Each is told once per head and reason; a session that cannot take it now gets it after the next report while the link is assigned, and a closed task is told nothing.
Notices that wait are handed in the order the hub told them, and a newer one never replaces one that waits.
An outcome names the head of its attempt, also when the report that carried it already read a newer head, and it is handed also when the device did not read that head (the notice then says so).
Nothing is told while a required light workflow has no run on the head and no check failed ("Missing light checks"): the red checks or the red guard are then only the missing runs.

## Missing light checks

A finished head in a class with a clean Review 1 whose light checks never ran (no run of a workflow the trusted `lifecycle` requires, `platform-pr-check`) gets them started once: the hub orders the device to start `ci-after-review-1.yml` with `pr=<n>` with the merge account (audit event `dispatched`), and merges once they are green.
A head in no class waits `not_eligible` first and gets no start (ADR-1276).
A red check never starts it; an order whose answer was lost is not repeated for the same head: a new head, or a person who starts the gate by hand (`gh workflow run ci-after-review-1.yml -f pr=<n>`), goes on.
The hub's start is a `workflow_dispatch`, whose job condition always holds; the gate's script then reads the Review 1 block as strict JSON, so a spaced `"defects": 0` starts the light checks like the compact form (only the `issue_comment` trigger asks for the compact text).
What still differs is how the poster is judged: the hub counts Review 1 as the guard does, a comment of the pull request's author, while the gate counts a comment of a person whose author association is `OWNER`, `MEMBER`, `COLLABORATOR` or `CONTRIBUTOR`, or of an allowlisted platform App, and never another bot.
For a head whose only clean Review 1 comment comes from an author the gate does not count (another bot), the start therefore does nothing: the head waits with `checks` or `guard`, and the task is not told, because its light checks are still missing.
A second Review 1 comment of the same head and result is refused as `review_duplicate` (ADR-1145), so the remedy is a person's start of the gate by hand (`gh workflow run ci-after-review-1.yml -f pr=<n>`); the next head's Review 1 comment of a poster the gate counts starts it by itself.

## Drafts

A finished pull request in a class (ADR-1276) that is still a draft is marked ready for review by the hub (ADR-695, owner decision of 2026-12-14, point 8 "Ready").
The hub orders it once per head, when the draft is the only thing that holds the merge: no person's draft hold, the reviews Ready needs (`docs/a38.md`, "Which reviews Ready and a merge need") clean on the head, no red check, no fork, no release, no protected path, a valid text and a merge method.
Ready does not wait for the two conditions on rules documents (`rules_mixed`, `rules_release`).
The device marks it with the merge account (audit event `readied`), and the task is told once the mutation went through.
When the call fails, the task is told instead that the pull request is still a draft, with the code (for example `GitHub 403`).
The next report then starts the light checks as under "Missing light checks", and the hub merges once they pass.
A person who keeps a draft on purpose sets a draft hold (the lifecycle's hold) or sets the link's auto-merge `off`; a held draft is never marked ready.
The merge account needs `contents: write` and `pull_requests: write` for it, as for any change of a pull request's draft state.

## Not built yet

- The release pull request does not yet list the auto-merged pull requests (read the pull requests merged by the merge account on GitHub).
- `workgroup_off` and `no_merge_account` are only shown on the pull request, not told to the task: without the merge account no device reads the facts of the head.

Why a pull request waits is recorded on its task: every new head or new first missing condition is an audit row `pr.auto_merge` with the event `waiting`, the condition as `reason` and the facts, and facts that could not be read are one such row with `unread` and no facts until a report reads them again.

## What a person still merges

Every release pull request into a production branch (`staging` -> `main`), every pull request from a fork, every pull
request that changes a protected path of ADR-695 §4 (every file below `.github/`, `.agent/ci.json`, the guard, the auto-merge code and its contracts, ADR-695, `docs/pull-request-lifecycle.md`), and
every pull request a person set `off`.
A pull request that changes rules documents alone the hub merges once an admin of the repository released exactly its head (ADR-4767).
The hub merges no release pull request by itself: an agent merges `develop` -> `staging` with `agent-platform merge request --release` (`docs/a38.md`, "Ready and who merges").

## Faults

- Shown: `workgroup_off`
  - Meaning: the workgroup switch is off
  - Remedy: step 5
- Shown: `no_merge_account`
  - Meaning: the switch names no merge account
  - Remedy: steps 1, 2 and 5
- Shown: `unread`
  - Meaning: the device could not read the pull request with the merge account
  - Remedy: install the merge account on the repository (step 1); check that a device serves the workgroup
- Shown: `release_base`, `protected_path`, `fork`
  - Meaning: never automatic
  - Remedy: a person merges
- Shown: `rules_mixed`
  - Meaning: the pull request changes rules documents (`rules/`, `CONTRIBUTING.md`, `REVIEW.md`, `AGENTS.md`) and other files ([ADR-4767](../adr/4767-rules-documents-change-alone-and-with-an-admins-release.md))
  - Remedy: put the rules documents into a pull request of their own; nothing lifts this
- Shown: `files_unread`
  - Meaning: the hub does not know every changed file of the head, so it can rule out neither a protected path nor a rules document: GitHub's list did not read, or may be cut because it holds 3,000 files or more (ADR-4767)
  - Remedy: none for a list that did not read, the hub reads it again with the next facts of the head; split a pull request of 3,000 files or more
- Shown: `rules_release`
  - Meaning: the pull request changes rules documents alone, and nobody whose release counts released exactly this head: neither an admin of the organization the repository belongs to nor an admin of the repository on GitHub
  - Remedy: an admin of the organization the repository belongs to, or an admin of the repository on GitHub, has their agent run `agent-platform pr release-rules --repo <owner>/<name> --pr <n>`; every new head needs a new release.
    A person whom GitHub lets merge can also merge it with their own GitHub account, past this condition; the merge of an admin with one of the two roles is their release by that act.
    The role in the organization gives no right on GitHub, which such a merge needs
- Shown: `not_eligible: no_class`
  - Meaning: the head is in no class of ADR-1276 the hub merges: it is not tests only, and its text declares no bug fix and no switched feature
  - Remedy: a bug fix or a switched feature adds its declaration to the text (section ADR-1276 above), or an admin sets a merge order that covers it (section "Merge orders of a person"); otherwise a person merges it
- Shown: `not_eligible: class_declaration`, `class_unconfirmed`, `class_paths`, `bugfix_without_test`, `switch_on`, `switch_unread`
  - Meaning: the class the text declares does not hold: the declaration is out of form, the two reviews of the head do not both confirm it, a path the class may not change, a bug fix without a test or without a change beside tests, a switch value of staging or production changes or the switch is on there, or the switch file does not read or the switch is missing
  - Remedy: fix the declaration or the change; a change that really switches staging or production is merged by a person
- Shown: `not_eligible: unread`
  - Meaning: the facts the hub kept for the head carry no class (facts kept before the hub built the class)
  - Remedy: wait for the hub's next build of the head's facts (it rebuilds kept facts older than 5 minutes); otherwise a person merges it
- Shown: `not_eligible: not_asked`
  - Meaning: as `unread`, for a pull request set `on` or of a task with the mode `auto_merge`
  - Remedy: wait for the hub's next build of the head's facts (it rebuilds kept facts older than 5 minutes); otherwise a person merges it
- Shown: `guard` for a pull request of a repository in `a38.guard_removed`
  - Meaning: the gate posted `agent/approval` on the head and it is not `success` (a missing one holds nothing there since the owner decision of 2026-12-14: the hub checks the reviews the merge needs itself)
  - Remedy: read the gate's check run on the head; it is red while a check the ruleset requires is missing or red
  - Since the hub-only merge of 2026-12-18 `a38.guard_removed` names `DFXswiss/agent`, `app`, `front-api`, `wallet-api`, `packages`, `docs` and one private repository (ADR-871, addendum of 2026-12-18), and since 2026-12-24 also `wdk-protocol-fiat-dfx`, `agent-core` and another private repository (addendum of 2026-12-24); no `A38 / report` status is waited for there any more
  - Since 2026-12-26 it also names `21gifts/app` and `21gifts/api` (addendum of 2026-12-26), with the same effect
  - In any other repository `guard` means the guard's status `A38 / report (<base>)` is missing, pending or red; a repository whose guard was retired belongs into `a38.inline` and `a38.guard_removed` of the approval policy (a person's change of a protected path)
- Shown: `review1`
  - Meaning: no Review 1 comment the guard counts names the head, or it reports a defect
  - Remedy: the task's session posts Review 1 for exactly this head
- Shown: `migrations`
  - Meaning: the migrations of the head do not fit the tip of the base by the hub's own judgement, `agent/migrations` is red or pending, or the hub could not read or judge them yet
  - Remedy: take the base into the branch and run `python3 scripts/check_migrations.py`, which names what the loader refuses: a number or ID twice, a gap, a wrong name or requirement; when it says `ok`, the branch edits, renames or removes a migration of the base, so restore that file byte for byte from the base; a judgement that could not read comes again with the next build of the facts
- Shown: `pr_text`
  - Meaning: the title or text breaks CONTRIBUTING.md "Pull request text"
  - Remedy: the task's session fixes it with `github.update_pull_request`
- Shown: `merge_method`
  - Meaning: GitHub allows neither a merge commit nor a squash on the base, or the methods could not be read
  - Remedy: a person allows a squash or a merge commit in the base's ruleset; when the methods could not be read, the hub reads them again with the next build of the facts
- Told: the hub stopped asking for the Ready of the head (`not_ready` with `stopped`) or has no writer for the
  organization (`not_ready` with `ready_writer_unavailable`)
  - Meaning: three hub Ready intents of the head ended without the write, those that failed for a reason that passes by
    itself (not sent, a rate limit, a server error, no answer) not counted, or no pull request lifecycle writer of the coordinator role is available for the organization
    (`prflow.live.WRITER`, `OrgWriters.writer_of`, ADR-1759 section 7; the merge executor's `merge` token never writes
    Ready, ADR-1939 section 2)
  - Remedy: a person marks the draft ready (or pushes a new head); with a writer the hub writes the Ready of a head
    still a draft by itself
  - The writer: the hub's start registers it for the organization `core_repos_org` when `dfx_app` is configured
    (`prflow.ready_writer.register`): the full writer while the switches `hub_pr_orchestration` and `hub_pr_live` are on
    (ADR-1661, addendum of #2801), else the Ready-only writer while `hub_self_merge` or `pull_records_outside_hub` is on
    (docs/platform/pull-request-records.md, "The hub acts outside the core repositories"); an operator checks these two
    settings and that the installation reaches the repository, since no other step registers a writer
- Audited, not told: `not_ready` with `ready_writer_unavailable` for a watching runner below version 7 or of an unknown
  version
  - Meaning: such a runner's own Ready rule would judge Review 2 with the base's `review2_model`, so the hub gives it no
    `ready` order (ADR-1932, amendment of 2026-12-22 point 3), and the hub has no writer for the organization; the
    runner's sessions get `runner_outdated` for every `github.update_pull_request`, while their VM work goes on
  - Remedy: update the device to a runner of version 7 or later; meanwhile a person marks the draft ready, or the hub
    writes it once the organization has a writer (above)
- Told: the hub set a newer head back to draft (`not_ready` with `ready_reverted`)
  - Meaning: a push reached the pull request while the hub wrote the Ready of the older head, so GitHub marked the
    unreviewed newer head ready; the hub converted it back to draft through the same writer (ADR-1939 section 2)
  - Remedy: the task's session orders Review 1 and Review 2 of the new head; the hub writes its Ready once those Ready needs (`docs/a38.md`, "Which reviews Ready and a merge need") hold
- Told: the start of the light checks failed (`dispatch_failed`) with GitHub's code, or - only on a runner before WP-29b
  (a runner without the raise file `ADR-1939.json`, which does not announce `ready.hub`), which still carries out an older hub's Ready order - the draft is still a draft (`not_ready` with
  GitHub's code)
  - Meaning: the device's call with the merge account failed, for example with `403` for a merge account without `Actions: write` (or, on such an older runner, `Pull requests: write`); the hub does not order the start again for the same head
  - Remedy: an admin of the organization grants the merge account the missing right; then a new head, a person who marks the draft ready, or a start of the gate by hand (`gh workflow run ci-after-review-1.yml -f pr=<n>`) goes on
- Told: the hub's own Ready of the head did not happen (`not_ready` with `merge_outdated` or `upstream_error`), only
  through a runner of WP-29b
  - Meaning: the hub's job `prflow.ready` ended without the write; the hub asks for it again, at most three times per
    head; an attempt that never left the hub (a rate limit, no token, no connection) counts as none of them, and the
    next one waits 1 minute after it, then twice as long each time, at most 30 minutes
  - Remedy: nothing to do; after the third, `not_ready` with `stopped` above
- Audited, not told: `readied` with `merge_outdated` or `upstream_error`
  - Meaning: the hub's own pass asked for the Ready of the head again after an attempt that ended without the write with
    this code (`automerge.store._ready_failed`), without a device's report and only while the head still meets the
    conditions of the Ready (`conditions.ready_wanted`)
  - Remedy: nothing to do; the same bound of three per head holds
- Logged: `ready not recorded pull=… head=… reason=…` or `automerge.hub_decide ready dropped link=… reason=…`
  - Meaning: the hub wanted to take the draft out of draft and did not, for the reason named; its decision was rolled back, so neither the audit nor the task shows it (ADR-3487)
  - Remedy: nothing to do for a reason that passes (`facts_unavailable`, `stale_head`); `hub_writer_unavailable`: make the writer ready for the organization, as for `executor_unavailable` below
- Shown: `not_admin`
  - Meaning: no task of an admin of the organization created the pull request, or the hub knows no task that created it, so the hub neither merges it nor takes it out of draft by itself (ADR-695, addendum of 2026-12-26)
  - Remedy: an admin of the organization or a person with a merge grant asks for the merge (`agent-platform pr merge`), or an admin sets a merge order (`agent-platform wg merge-orders`), or an admin of the repository releases its head when it changes rules documents alone (`rules_release` above); the setting `on` and the mode change nothing
- Shown: `waits_for`
  - Meaning: the hub keeps that the pull request waits for a person, so it neither sets it Ready nor merges it (ADR-695, addendum of 2026-12-25)
  - Remedy: a person with the right to it sets the pull request's auto-merge to `on` or `inherit` (its page, or `agent-platform pr auto-merge`), which ends the wait at once
- Shown: `earlier_open`
  - Meaning: the line `Merge order` of the text names an earlier pull request (`#N first`, `after #N`) that is still open
  - Remedy: nothing to do; the hold ends once that pull request is merged or closed; a wrong line is corrected in the text, also one of pull requests that name each other: while the hub leads them, one of them gets that job by itself (ADR-3371 point 5)
- Shown: `no_change_yet`
  - Meaning: the head changes no file against its base, so the hub neither sets it Ready nor merges it (ADR-695, addendum of 2026-12-29)
  - Remedy: the task's session pushes the change, and the new head is reviewed; a pull request that needs none is closed
- Shown: `heavy_rows`
  - Meaning: the rows of the heavy runs are the first hold of the draft the hub names: one is open or red (ADR-3478); others may follow, such as a missing Review 2, requested changes, the text, a summary, a protected path or the merge method
  - Remedy: the task runs the heavy runs its change needs and enters their results; the hub then judges what remains, names the next hold and marks the draft ready once there is none
- Shown: `summary_missing`
  - Meaning: the text of the draft lacks a summary block its repository requires
  - Remedy: the task adds it with `github.update_pull_request`
- Shown: `not_mergeable`
  - Meaning: GitHub reports a conflict with the base, or does not report the pull request as mergeable yet; a draft shows it only for a conflict
  - Remedy: the task resolves the conflict; no light check starts before
- Shown: `ready_writer_unavailable`
  - Meaning: nothing else holds the draft, but the hub has no coordinator-role writer for the organization now
  - Remedy: a person marks it ready, or an operator restores the writer; the hub then marks it ready itself
- Shown: `ready_stopped`
  - Meaning: nothing else holds the draft, but the hub's three tries to mark this head ready ended without the write (`not_ready` with `stopped`)
  - Remedy: a person marks it ready; a new head starts anew
- Shown: `ready_unread`
  - Meaning: nothing else holds the draft, but the hub could not read the timeline that names a person's hold, its approval policy did not load, or the check `heavy test rows` has no result it could read (ADR-3478), so its Ready rule refuses
  - Remedy: nothing to do, the hub reads them again with the next build of the facts; when it stays, a person marks it ready, and an operator reads why the approval policy does not load or the check has no result
- Shown: `draft`
  - Meaning: the hub knows of nothing that holds the draft: it can mark it ready, or it has no facts of a new head yet (ADR-695, addendum of 2026-12-31)
  - Remedy: nothing to do, the hub marks it ready once nothing else holds it, or names the hold once it has the facts; when it stays, read the log line `ready not recorded` or `ready dropped` above
- Shown: `review2`, `checks`, `draft_hold`, …
  - Meaning: a condition of §3 is missing on the head
  - Remedy: the task's session goes on as usual; nothing to do (missing light checks are started by the hub, "Missing light checks")
- Shown: `executor_unavailable`
  - Meaning: every condition holds, but the hub hands no attempt to its merge executor now: the executor or `merge_criteria_hub` is off, the shared provider is not ready, or the merge writer cannot write for the link's organization; no device merges instead (WP-29a)
  - Remedy: an operator switches the executor on or makes the provider ready for the organization (ADR-1660); the hub decides a finished link again within seconds (`automerge.hub_decide`), any other at its next report, or a person merges it
- Shown: `out_of_scope`
  - Meaning: every condition holds, but the repository is outside the organization's authorized scope of the merge executor (not listed or not coordinated for the organization)
  - Remedy: an admin adds the repository to the organization's coordinated repositories; otherwise a person merges it
- Shown: `constraints_unjudged`
  - Meaning: every condition holds, but the executor cannot pass the workgroup's own merge constraints (ADR-1316 D-7): no kept constraints for the newest settings event, disputed ones, or constraints that ask for passed verdicts or separate duties
  - Cause: the link's `detail`, the `state` of `GET /v1/workgroups/{wg}/merge-constraints` and the notification `workgroup.merge_constraints` to the organization's admins name it: `stale` or `unpublished` (nothing published for the newest settings), `disputed` (two publications differ); without a `detail` the settings themselves leave the merge to a person
  - Remedy for `stale` and `unpublished`: the person who saved the settings, or their connected agent, runs `agent-platform wg settings publish --wg <wg_id>` or publishes them on the workgroup's settings page
  - Remedy for `disputed`, and for `stale` when that person is not there: a person with `wg:write` saves the workgroup's settings again
  - The hub then takes the waiting merges up again by itself, and with them every merge a person ordered that was refused only for this since the constraints stopped being current; nobody orders it again
  - One is left refused when its head or base moved, the pull request closed, another rule refused it as well, or a newer request of the pull request exists: order that merge again
  - The admins are told once per settings event and cause, also when no merge waits: 60 seconds after a save whose publication did not come, and at once of a dispute
- Shown: `merging` for a round or longer
  - Meaning: the hub's executor holds the request (queued, running, or in a base's merge queue), or a device still holds an attempt an older hub ordered before WP-29a whose outcome it has not reported
  - Remedy: nothing to do; the executor's end or the device's report settles it; an attempt a device holds without an outcome is settled from the pull request with the merge account, so it stays `merging` only while the merge account cannot read the pull request (step 1)
- Shown: `refused`
  - Meaning: the executor's request was refused for exactly the head (GitHub's rules, a stale head, the workgroup's criteria), or a person cancelled it; a device's refusal comes only from an attempt an older hub ordered; an unclear end is never `refused`
  - Remedy: check the rulesets (step 3), or fix what the code names
- Shown: `stopped`
  - Meaning: three refusals of one head
  - Remedy: fix the cause, then a person sets the pull request's auto-merge again (`agent-platform pr auto-merge ... on`, or `off`/`inherit` and then `on`, or the pull request on the task's page); a new head starts it again as well, and while the hub leads the pull request its session gets that job at once (ADR-3371 point 2)
