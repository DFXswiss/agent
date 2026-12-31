# ADR-3800: Re-run of workflow runs in every repository

Status: Accepted (2026-12-28), amended 2026-12-29 (section 3: the release branches are a setting of the organization; section 2: `current` asks every webhook the hub expects, and what it does not rule out), amended 2026-12-31 (section 3: no session re-runs a run that did heavy work in the CI)

- [KONZEPT](../KONZEPT.md): [E-102](../KONZEPT.md#e-102), [E-76](../KONZEPT.md#e-76), [E-93](../KONZEPT.md#e-93), [E-87](../KONZEPT.md#e-87)
- Deviates from DESIGN.md: no
- Summary: An admin of an organization re-runs any workflow run of any repository its GitHub installation reaches with `agent-platform workflow-run rerun`, also outside the repositories the hub coordinates; there a session may re-run a run of any branch of the repository itself, except a release to production; which branches release is a setting of the organization.

(Numbered after its pull request, `adr/README.md`.)

## Context

On 2026-12-28 a run of a repository that is not on the organization's list of repositories the hub keeps could not be re-run through the platform, though its GitHub App may write there and GitHub would have let the owner do it:

1. `agent-platform workflow-run rerun` and `workflow-run list` answered `workflow_run_not_kept`; the tool refused before it asked the hub, and the hub knew only listed, coordinated repositories.
2. The session operation `github.rerun` answered `rights_denied`, because the run belonged to no pull request of the session's own task.

Rule [E-102](../KONZEPT.md#e-102) says that what the owner can do on GitHub is possible through the platform.
[ADR-3726](3726-what-a-person-may-do-on-github-works-on-the-platform.md) let a person re-run a run in the browser through their own GitHub account, but only in the repositories whose pull requests the hub keeps.
[ADR-3819](3819-a-person-acts-on-github-in-every-repository-and-from-the-command-line.md) of the same day brings that act of the person, confirmed with a passkey, to every other repository.
This decision covers there the re-run by the App, which needs no confirmation of a person, and the operation of a session.

## Decision

### 1. The hub re-runs a run outside its list for an admin

`POST /v1/orgs/{org}/workflow-run-requests` with `action` `rerun` takes a repository the hub does not coordinate, once the organization's GitHub installation reaches it (`hub.installation_reach`, `Coordination.reachable`).
It reuses the routes, the job `workflowruns.send` and the sender of the other requests (`agent_hub.workflowruns.outside`), and keeps such a request in a table of its own, `hub.workflow_run_outside`.
The reason is section 4: a hub rolled back to the code before this decision must not show it.

- Who may: an admin of the organization, the right develop, staging and main already ask for ([ADR-1259](1259-sessions-start-allowed-workflows.md)).
  The write goes out with the App, so it must give nobody a right that person does not have.
  Everybody else gets `org_admin` before the hub looks at the repository, so nobody learns from the answer which repositories the installation reaches.
- What: any run of any branch, its failed jobs or every job.
  The reviewed list, the hard deny, Review 1 and the slot of the branch do not apply: they are rules for repositories the hub coordinates, and there they stay.
- GitHub judges the run.
  The hub stores the request and answers at once; the job sends it, and GitHub's refusal ends it `refused` with `http_<status>`, which the tool explains.
  A run the hub's mirror does not know is sent all the same.
- Who reads the request afterwards: the user who asked and the admins of the organization.
  It names a repository, a branch and a commit, so every other member gets `404 not_found`, as for an unknown ID.
- Right before the call the hub checks again: the user's right, the reach of the installation, that the repository is still not coordinated (`repository_kept` otherwise), and, where the mirror named the attempt, that the attempt is the same (`run_changed`).
- The request never names the attempt it made.
  GitHub's answer to a re-run names none, and the hub's mirror keeps no fact that says who asked for an attempt.
  The attempt right after the one it followed can be somebody else's whose delivery came late, so the request shows its state alone, and the list below shows the run at its newest attempt.
- `workflow-run start` outside the list stays refused, with the new reason `start_outside`.
  A session's agent stays refused as before.

### 2. The list outside the repositories the hub coordinates

`GET /v1/orgs/{org}/workflow-runs` answers what the hub's mirror holds of the repository from GitHub's deliveries (`hub.gh_workflow_run`), with `outside` true and no permitted workflow.
`current` is true only while the ledger of [ADR-2032](2032-webhook-deliveries-replace-github-reads.md) compares every webhook and knows of no delivery of a run that the hub missed:

- every webhook the hub expects was compared with GitHub's list within the last 90 seconds; one that was never compared, or not for a day, keeps `current` false, and only an App of which GitHub said within that time that it has no webhook (`hook_missing`) is passed over, because it sends nothing, and at least one webhook must be compared;
- no gap names a run's delivery, or no event, of this repository or of none, that is not stored since;
- there was no pause longer than GitHub keeps its list.

It asks for the time since the oldest shown run when older ones were left out, else for all the time the ledger covers, because any missing run would be shown then.
A delivery lost after the last comparison shows in the next one, about 30 seconds later.
The ledger knows only what GitHub's list names, so `current` does not rule out three cases:

- a delivery GitHub lists late: more than about a minute late the next sweep of the list finds it, up to about 5 minutes later; more than 10 minutes late possibly none does;
- a delivery GitHub never lists, or lists in a form the hub does not read;
- a delivery lost between the last comparison of a webhook and the removal of that webhook at GitHub.

What GitHub sent before the ledger began, or while the hub did not serve the owner, no gap tells: such a run is one of the older ones that may be missing.
The hub reads nothing at GitHub for it: rule [E-93](../KONZEPT.md#e-93) leaves reads to the background synchronizer, and the mirror takes the deliveries of every repository the App sends.
An older run may therefore be missing; the tool says so, and a re-run takes the ID all the same.

### 3. The session operation `github.rerun`

The runs of the task's own pull requests stay as they were, but for those that did heavy work in the CI ([amendment of 2026-12-31](#amendment-2026-12-31-no-session-re-runs-a-run-that-did-heavy-work)).
Beside them the hub decides, from the facts of the run the device names (`rerun_target` of the registration) and from the deliveries it keeps (check H4d, `agent_hub.operations.rerun`), whether a session may re-run a run.
The device decides nothing here ([E-76](../KONZEPT.md#e-76)).

| Run that is not of the task's own pull request | Decision |
|---|---|
| Head in a fork, or in a repository GitHub does not name any more | refused `fork` |
| Event `release`, `deployment` or `deployment_status` | refused `release_event` |
| Event or branch not known; workflow file not known, but for a push run | refused `unknown` |
| Branch whose name holds a word of the hard deny, or one of the release branches of the organization | refused `release_branch` |
| Every event but `push`, and a workflow file whose name the hard deny holds | refused `release_workflow` |
| Listed, coordinated repository of the task's organization | refused `coordinated` |
| The hub's deliveries say that the run is a tag's | refused `tag` |
| The hub's deliveries do not prove that the run is a branch's | refused `unknown` |
| Every other run of the repository itself | passes, and GitHub judges it |

A release to production stays with a person, and in a coordinated repository the hub gives the one heavy slot of each branch and the order of the runs.
Each refusal names its reason and the way that works: `agent-platform workflow-run rerun` by an admin, or GitHub.
The hard deny is the list of words of [ADR-1259](1259-sessions-start-allowed-workflows.md) (`deploy`, `release`, `prd`, `prod`, `production`, `publish`), also inside a longer word: a branch `production`, `prod` or `release/1.2` is a release branch.
The release branches are a setting of the task's organization ([amendment of 2026-12-29](#amendment-2026-12-29-the-release-branches-are-a-setting)), `main`, `master` and `staging` until an admin changes them.
A push run is judged by its branch alone, so one on `develop` of a workflow whose file is named after a release passes.
The branch of a run of any other event does not tell what it releases: of a `workflow_run`, a `schedule` or a `repository_dispatch` run GitHub names the default branch.
Such a run is therefore judged by its workflow file too, whichever branch GitHub names.
A name is all the hub sees: a release whose workflow file and branch are both named neutrally is not recognized, and GitHub's own rights and environment protection hold it.

The device names the whole file name of the workflow, also one that holds an `@`, and takes away only a ref behind its ending (`.yml@refs/heads/...`).
Any other path is a workflow file not known.

GitHub names a tag as the `head_branch` of a tag's run, and no field of a run tells the two apart.
The hub tells them by what it keeps of GitHub's deliveries, as rule E-93 wants it (`agent_hub.workflowruns.origin`):

- A run of `pull_request` and its kin is always a branch's.
- A run of an event that always runs on the default branch, such as `schedule`, `workflow_run`, `repository_dispatch` or `issue_comment`, is a branch's when the mirror keeps the named branch as the repository's default one.
- A run of `push` is a branch's when a push delivery stored around the time GitHub made the run names `refs/heads/<branch>` at the run's commit, and none in that time names `refs/tags/<branch>`.
  The time is from 10 minutes before to 5 minutes after.
  GitHub's own list of the webhook's deliveries must also show that the hub missed no push in that time, since the one it missed may be the push of a tag of that name at that commit (below).
- A run of every other event, `workflow_dispatch` among them, is never proven to be a branch's: no delivery the App's webhook sends names its ref.

So a push run on `develop` of any repository whose deliveries the hub has passes, also after its branch was deleted.
A run is `unknown` when it is older than the stored deliveries, when its push reached the hub only later, or when somebody started it by hand.
Subscribing the App to `workflow_dispatch` would close the last gap; that is a change of the App's settings, not of this decision.

What the hub missed it knows from the ledger of [ADR-2032](2032-webhook-deliveries-replace-github-reads.md), which compares GitHub's list with the stored deliveries and keeps each one the hub did not hold as a gap, for good (`hub.gh_delivery_gap`).
A push run is `unknown` when such a gap lies in the time above and names a push or no event, of this repository or of none, whether it is open or closed:

- a push refused for its size, its signature or its owner has a gap;
- a push that came only with a redelivery after the ledger had compared it keeps its gap, closed `stored`, however late it came;
- a push the ledger could not see yet has none, so the list must have been compared once more 65 seconds after GitHub made the run, and from before the pushes on without a pause longer than GitHub keeps its list.
  A session therefore re-runs a push run at the earliest one to two minutes after it was made.

What remains is a push that no gap in that time names although the list was compared:

- GitHub never listed it, listed it more than 10 minutes after it was sent, or listed it in a form the hub does not read;
- it went to a webhook whose list the hub never compared, or stopped comparing a day before the others;
- somebody redelivered it by hand before the ledger first compared it: it was stored more than 5 minutes after the run and so has no gap, or it failed again and its gap has the time of that later attempt;
- GitHub sent it for the first time only after that comparison: the hub sees it once it is stored or has a gap, but only when it was sent within 5 minutes of the run;
- GitHub listed it only after that comparison, though within the 10 minutes, until a later comparison finds it;
- it was sent after the start of a comparison that took longer than 65 seconds, until the next one, which follows within about 30 seconds.

A tag's run then counts as the branch's only if that push was the tag's and a branch of the same name was pushed at the same commit in the same minutes.

The hub checks only the list of the task's own organization.
A repository another organization has listed is therefore judged as outside the list for a task whose GitHub account may write to it: `coordinated` does not refuse its run, while every other row of the table holds.

### 4. Older versions

- `limits.api` 20 says that the hub takes `rerun_target`; towards an older hub the runner re-runs only the task's own runs, as before.
- A runner before this change names no facts and refuses every other run itself; the hub lets its registration pass.
- The previous hub code runs on the two migrations: one creates the table, the other adds an index to `hub.gh_delivery_gap`, built concurrently so that it blocks no writer.
  Neither changes a column or a row of an existing table; the first one adds a trigger to `hub.workflow_run_request`.
  It shows every row of `hub.workflow_run_request` to every member and sends every queued one, but it never names `hub.workflow_run_outside`: when it serves again after a rollback, a request outside the list stays hidden and unsent.
  The newer code ends what waited longer than an hour `expired`.
- That hub does not know the `idempotency_key` of such a request, and each table has a unique key of its own.
  The trigger `workflow_run_key` of both tables therefore refuses a key the other one holds, as a unique violation that says nothing of the other request.
  It first takes the lock both hub versions take for a key, so of two inserts at once the second sees the first.
  The previous hub code answers it `503 unavailable`, stores nothing and sends nothing; with a new key the request passes.
  So a key names one request before a rollback, during it and after the next upgrade.

## Consequences

- A re-run may start a deployment of a repository outside the list, when an admin orders it, exactly as on GitHub.
- A session may repeat a failed run on `develop` of a repository outside the list; such a run may publish what it published before.
- `own` is a fact the device names, as before this change (item GA-02 of the [runner inventory](../runner-logic-inventory.md)).
- Every new decision reads the hub's tables only, by index, and no request calls GitHub ([E-87](../KONZEPT.md#e-87), ADR-1191).

## Alternatives considered

- **Put the repository on the hub's list first** (`repo watch add`): it brings the hub's rules on a repository nobody asked to coordinate, only to repeat one run.
- **Read the runs of the repository at GitHub on demand and keep them**: a second way to synchronize beside the mirror, against E-93; the mirror already takes the deliveries of every repository.
- **Judge a session's re-run on the device**: refused by E-76.
- **Read the refs of the run's branch name at GitHub**, on the device: a direct read of a fact the deliveries hold, against E-93, and it tells how the refs are now, not what started the run.
- **Show the attempt right after the one the re-run followed**: a re-run somebody else asked for just before gets that number, and its delivery may come after the own one.
- **One table of keys that both tables fill**: a third table, its rows and its backup for what one lookup by the existing unique indexes tells.
- **A column `outside` in `hub.workflow_run_request`**: the previous hub code does not know it and shows such a request to every member after a rollback.

## Amendment (2026-12-29): the release branches are a setting

Section 3 named `main`, `master` and `staging` as a constant of the hub's code.
A rule of an organization about a repository, a branch or a person is a setting and never a constant ([ADR-1153](1153-a-merge-never-waives-review-2-or-its-fixes.md), amendment of 2026-12-26), so the list is now one.

- **The setting.**
  `hub.org_release_branches` (migration `20261229000500_org_release_branches`) keeps one row per organization: at most 10 names in lower case, compared with a run's branch in any case.
  The list holds for every repository a task of the organization names, because check H4d judges repositories nobody listed.
- **The initial value.**
  Exactly `main`, `master` and `staging`: the default of the column.
  The migration writes it for every organization there is, and the genesis of a new one writes it with the organization.
  No organization loses or gains a refused branch with the deploy.
- **Fail closed.**
  Without a row every branch is a release branch, and a read that fails fails the registration; no code falls back to a list of its own.
- **Who changes it.**
  An admin of the organization, on the page "When the hub merges" (`/o/:org/settings/merge-rules`), with `agent-platform repo release-branches set` or `PUT /v1/orgs/{org}/release-branches`.
  A member and a session read it (`GET`), and a session never changes it (`403 mode_needs_instruction`).
  Each change is the audit row `org.release_branches` with the person and the names before and after, and the replaced row stays in `hub.row_history` (E-66).
- **It acts at once.**
  Check H4d reads the row by its primary key with every registration, so a change counts with the next one.
- **What it does not change.**
  The words of the hard deny hold with every list, an empty one included: `production`, `prod` or `release/1.2` stays refused.
  The task's own runs, an admin's own re-run (section 1) and every other rule on a branch, such as those of a merge or a start, do not read it.
- **Older versions.**
  The previous hub code neither reads nor writes the table and keeps its constant.
  An organization it creates after the migration has no row, so every run outside its tasks' own pull requests is refused `release_branch` until an admin saves the list.

Alternatives considered: a column of `hub.core_merge_rule` holds only for listed repositories, which H4d refuses as `coordinated` anyway; a default in the code when the row is missing is the constant again.

- Contract: `contracts/changes/ADR-3800.md`.

## Amendment (2026-12-31): no session re-runs a run that did heavy work

Heavy work never runs in the CI, not on an order either ([ADR-4554](4554-no-workflow-runs-a-heavy-suite.md)).
The repositories removed the workflows that did it, but their old runs stay at GitHub, and `staging` or `main` may hold a file until the next release.
A run keeps the workflow of its commit, so `github.rerun` of an old run of the task's own pull request started the heavy work again.

- **What is refused.**
  Every run whose workflow file did heavy work, with the reason `heavy_workflow`: on every branch, however old, for its failed jobs and for every job, the task's own runs included.
  Check H4d asks this first, before `own`.
- **The list.**
  `HEAVY` of `agent_hub.workflowruns.catalog` names the files per repository, beside the lists of the workflows the hub starts, because `test.yml` was heavy in `DFXswiss/agent` and is a light check in `DFXswiss/front-api`.
  They are the files that did the heavy work, as each repository's own check of the CI or that check's test names them: `DFXswiss/agent`, `DFXswiss/app`, `DFXswiss/backend`, `DFXswiss/front-api` and `DFXswiss/wallet-api`.
- **What to do instead.**
  The sentence of the refusal says it: the touched test runs with `test.run` and their rows, visual baselines with the script the repository names.
- **What stays.**
  Every other run of the task's own pull requests runs again as before, its failed jobs and all jobs alike.
  What a person does on GitHub is not touched.
  Outside the list of the hub an admin still orders any re-run (section 1); of a coordinated repository the hub runs again only what its reviewed list names, and no heavy workflow is on it.
- **Cost.**
  The repository and the file stand in the facts the device names already, so the check adds no statement and no request to GitHub.
- **Older versions.**
  The reason is named only to a device that announced `rerun.heavy`; an older runner gets the same refusal without it, because its parser takes no reason it does not know.
  A runner that names no facts cannot be judged, and its task's own runs pass as before.

Alternatives considered: a refusal on the device decides there what the hub can decide, against E-76; the words of a file name (`e2e`, `visual`) would miss `test.yml` and hold light checks; removing the old runs at GitHub destroys their logs.

- Contract: `contracts/changes/RERUN-HEAVY.md`.
