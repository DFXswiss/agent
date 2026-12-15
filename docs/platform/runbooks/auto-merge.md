# Auto-merge: switching it on for a workgroup

[ADR-695](../adr/695-auto-merge-per-task-and-pull-request.md) (KONZEPT E-60, accepted by the owner on 2026-12-11).
The platform merges a pull request with auto-merge into an allowed base once every condition of ADR-695 §3 holds on
exactly its current head; the hub decides, the device that watches the pull request reads the facts and carries the
merge out with the organization's separate merge account (§10, decision D4).
Nothing is on by default, and every step
below fails closed: until all of them are done, nothing merges and the pull request shows why
("Auto-merge: waiting - <reason>").

## What the owner does once

1. **Create the merge account (D4).**
   A GitHub identity of the organization that is used for nothing else, so that
   author, reviewer and merger stay apart: a second GitHub App of the GitHub organization (preferred, ADR-681) with the
   repository permissions `Contents: write` and `Pull requests: write`, read access to `Checks`, `Commit statuses`,
   `Issues` and `Actions` (the facts it reads: check runs, statuses, review comments, workflow runs), and nothing else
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
   into `develop` under the rules that already gate it (the required check `agent/approval` of ADR-871 once section 8 step 4 adds it, the A38 guard's
   status; a repository in `a38.guard_removed` of the approval policy runs no guard, and auto-merge takes the gate's
   `agent/approval` from the App `check_app_id` there, ADR-871 second addendum of 2026-12-11).
   Keep `staging` and `main` merged by people: the merge account must not be able to bypass their rules.
   A
   rule that requires a person's approving review on `develop` makes every automatic merge fail with "refused"
   (GitHub `405`); after three refusals of one head the pull request shows `stopped`.
4. **Optionally name the bases and extra protected paths** in the trusted `.github/pr-guard.json` on the default branch
   (a protected path itself, so a person merges that change):

   ```json
   "auto_merge": { "bases": ["develop"], "protected_paths": ["scripts/release/**"] }
   ```

   Without the key the base is `develop`.
   `staging`, `main`, the default branch when it is a release branch, every base
   of a release rule and every base in `a38.exclude` are never a base, whatever the file says.
5. **Switch the workgroup on** (an admin of the organization): in the web, the workgroup's settings, "Auto-merge" (the
   switch and the merge account), or

   ```sh
   agent-platform wg auto-merge --wg <workgroup> --on --identity <identity id>
   ```

   `agent-platform wg auto-merge --wg <workgroup>` shows the setting.
   `--off` stops every auto-merge of the workgroup at
   once; the settings of tasks and pull requests stay.

## Per task and per pull request (a person)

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

ADR-695, addendum of 2026-12-14: a pull request whose every changed file is Markdown, or whose every changed file is a
test file, is a candidate without a setting or a mode, once its repository names the class in the trusted
`.github/auto-merge.json` on its default branch and the steps above are done for the repository (merge account
installed, allowed to merge into `develop`, workgroup switch on).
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
- The pull request's link on the task shows no auto-merge state while its head is in no class; in a class it shows the
  first missing condition as any candidate does.
  After the merge the merge account comments on the pull request with the class and the head, and the task's audit
  row `pr.auto_merge` (`merged`) carries `change_class`.
- A pull request set `off` is never merged by its class.

## Only changes that alter nothing in production (ADR-1276)

[ADR-1276](../adr/1276-auto-merge-only-for-changes-that-alter-nothing-in-production.md) (owner's rule of 2026-12-15): every automatic merge needs a head in a class of the trusted `.github/auto-merge.json`, also for a pull request set `on` or a task with the mode.
A head in no class waits `not_eligible`, and the pull request shows why ("Auto-merge: waiting - not_eligible: <reason>").
Besides `markdown` and `tests` the file may name:

```json
"feature_off": {
  "paths": ["src/**", "web/src/**", "tests/**"],
  "except": ["**/migrations/**", "**/*.sql"],
  "flags": { "file": "src/agent_hub/features.json", "environment": "prd" }
},
"bugfix": {
  "paths": ["src/**", "web/src/**", "tests/**"],
  "except": ["**/migrations/**", "**/*.sql", "src/agent_hub/features.json"],
  "regression_test": true
}
```

- `feature_off`: the pull request's text declares `Auto-merge class: feature_off` and `Feature flag: <name>` (one line per switch, at most eight); the switch file is of the schema `features/v1`.
- `bugfix`: the text declares `Auto-merge class: bugfix`; with `regression_test` a changed path of the class `tests` must prove the fix.
- Both: Review 1 and Review 2 of the head each name the class in a line `Auto-merge class: <class>` (CONTRIBUTING.md, docs/a38.md rule 7).
- A runner before ADR-1276 reads a file with these classes as no classes: nothing merges automatically on its devices until it is updated.

## Not built yet

ADR-695 §10 point 8: no notice "merged automatically" to the task's session and none to the task owner after three
refusals (read the state on the task's pull request: `merged`, `stopped`); the release pull request does not yet list
the auto-merged pull requests (read the pull requests merged by the merge account on GitHub).
Why a pull request waits is recorded on its task while it is a candidate: every new head or new first missing condition is an audit row
`pr.auto_merge` with the event `waiting`, the condition as `reason` and the facts, and facts that could not be read are
one such row with `unread` and no facts until a report reads them again (the task's audit, also for its sessions).
`workgroup_off` and `no_merge_account` are only shown on the pull request, not recorded on the task.

## What a person still merges

Every release pull request (`develop` -> `staging`, `staging` -> `main`), every pull request from a fork, every pull
request that changes a protected path of ADR-695 §4 (workflows, `.github/pr-guard.json`, `.github/auto-merge.json`,
`.github/a38.json`,
`.agent/ci.json`, the guard, the auto-merge code and its contracts, ADR-695, `docs/pull-request-lifecycle.md`), and
every pull request without auto-merge.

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
- Shown: `not_eligible: paths`, `undeclared`, `declaration_invalid`, `flag_missing`, `flag_on`, `features_changed`, `flag_unused`, `no_regression_test`, `no_classes`
  - Meaning: the head is in no class of ADR-1276: it changes production or its class is not proven
  - Remedy: a person merges it; or the author splits the change, declares the right class or adds the missing switch or regression test, and the reviews run again
- Shown: `not_eligible: unconfirmed`
  - Meaning: the machine's checks of the declared class hold, but Review 1 and Review 2 of the head do not both confirm it
  - Remedy: the reviews of the head write the line `Auto-merge class: <class>` when the class is true; otherwise a person merges
- Shown: `not_eligible: unread`
  - Meaning: the class could not be read (a file list GitHub cut, a switch file that does not read, or a runner before ADR-1276)
  - Remedy: update the runner; a pull request with a cut file list is merged by a person
- Shown: `guard` with the fact `guard` `missing` for a pull request of a repository in `a38.guard_removed` (audit `pr.auto_merge` `waiting`)
  - Meaning: no gate has posted `agent/approval` on the head, because the phase-3 addendum of ADR-871 is not done yet: the rest of section 8 step 2 (follow-up 7: the App's active webhook and its permission Variables read), a DEV platform device that runs as the central executor and reads the webhook feed (ADR-538 P2, #1028) and step 3 (`AGENT_RUNNER_APPROVAL_GATE=on` on that device).
  - Remedy: an operator finishes the steps of the ADR-871 phase-3 addendum named above.
    Until then a person merges after checking the review comments and light checks of the head.
- Shown: `guard`, `review2`, `checks`, `migrations`, `draft_hold`, …
  - Meaning: a condition of §3 is missing on the head
  - Remedy: the task's session goes on as usual; nothing to do
- Shown: `refused`
  - Meaning: GitHub refused the merge (`405`: rules; `409`: the head moved)
  - Remedy: check the rulesets (step 3)
- Shown: `stopped`
  - Meaning: three refusals of one head
  - Remedy: fix the cause, then a person sets the pull request's auto-merge again (`agent-platform pr auto-merge ... on`, or `off`/`inherit` and then `on`, or the pull request on the task's page); a new head does not start it again
