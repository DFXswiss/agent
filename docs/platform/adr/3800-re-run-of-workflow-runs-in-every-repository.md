# ADR-3800: Re-run of workflow runs in every repository

Status: Accepted (2026-12-28)

- [KONZEPT](../KONZEPT.md): [E-102](../KONZEPT.md#e-102), [E-76](../KONZEPT.md#e-76), [E-93](../KONZEPT.md#e-93), [E-87](../KONZEPT.md#e-87)
- Deviates from DESIGN.md: no
- Summary: An admin of an organization re-runs any workflow run of any repository its GitHub installation reaches with `agent-platform workflow-run rerun`, also outside the repositories the hub coordinates; there a session may re-run a run of any branch of the repository itself, except a release to production.

(Numbered after its pull request, `adr/README.md`.)

## Context

On 2026-12-28 a run of a repository that is not on the organization's list of repositories the hub keeps could not be re-run through the platform, though its GitHub App may write there and GitHub would have let the owner do it:

1. `agent-platform workflow-run rerun` and `workflow-run list` answered `workflow_run_not_kept`; the tool refused before it asked the hub, and the hub knew only listed, coordinated repositories.
2. The session operation `github.rerun` answered `rights_denied`, because the run belonged to no pull request of the session's own task.

Rule [E-102](../KONZEPT.md#e-102) says that what the owner can do on GitHub is possible through the platform.
[ADR-3726](3726-what-a-person-may-do-on-github-works-on-the-platform.md) lets a person re-run a run in the browser through their own GitHub account, but only in the repositories whose pull requests the hub keeps.
This decision covers the others.

## Decision

### 1. The hub re-runs a run outside its list for an admin

`POST /v1/orgs/{org}/workflow-run-requests` with `action` `rerun` takes a repository the hub does not coordinate, once the organization's GitHub installation reaches it (`hub.installation_reach`, `Coordination.reachable`).
It reuses the table `hub.workflow_run_request`, its routes, its job `workflowruns.send` and its sender (`agent_hub.workflowruns.outside`); the new column `outside` marks such a request.

- Who may: an admin of the organization, the right develop, staging and main already ask for ([ADR-1259](1259-sessions-start-allowed-workflows.md)).
  The write goes out with the App, so it must give nobody a right that person does not have.
  Everybody else gets `org_admin` before the hub looks at the repository, so nobody learns from the answer which repositories the installation reaches.
- What: any run of any branch, its failed jobs or every job.
  The reviewed list, the hard deny, Review 1 and the slot of the branch do not apply: they are rules for repositories the hub coordinates, and there they stay.
- GitHub judges the run.
  The hub stores the request and answers at once; the job sends it, and GitHub's refusal ends it `refused` with `http_<status>`, which the tool explains.
  A run the hub's mirror does not know is sent all the same.
- Right before the call the hub checks again: the user's right, the reach of the installation, that the repository is still not coordinated (`repository_kept` otherwise), and, where the mirror named the attempt, that the attempt is the same (`run_changed`).
- `workflow-run start` outside the list stays refused, with the new reason `start_outside`.
  A session's agent stays refused as before.

### 2. The list outside the repositories the hub coordinates

`GET /v1/orgs/{org}/workflow-runs` answers what the hub's mirror holds of the repository from GitHub's deliveries (`hub.gh_workflow_run`), with `outside` true, no permitted workflow, and `current` false while the copy may be incomplete.
The hub reads nothing at GitHub for it: rule [E-93](../KONZEPT.md#e-93) leaves reads to the background synchronizer, and the mirror takes the deliveries of every repository the App sends.
An older run may therefore be missing; the tool says so, and a re-run takes the ID all the same.

### 3. The session operation `github.rerun`

The runs of the task's own pull requests stay as they were.
Beside them the hub decides, from the facts the device read at GitHub (`rerun_target` of the registration, check H4d, `agent_hub.operations.rerun`), whether a session may re-run a run.
The device decides nothing here ([E-76](../KONZEPT.md#e-76)).

| Run that is not of the task's own pull request | Decision |
|---|---|
| Head in a fork, or in a repository GitHub does not name any more | refused `fork` |
| Event `release`, `deployment` or `deployment_status` | refused `release_event` |
| A tag has the name GitHub gives as the branch | refused `tag` |
| Event, branch, or whether it is a tag, not known; workflow file of a dispatched run not known | refused `unknown` |
| Branch `main`, `master` or `staging` | refused `release_branch` |
| Dispatched run of a workflow whose file name the hard deny holds | refused `release_workflow` |
| Repository the hub coordinates | refused `coordinated` |
| Every other run of the repository itself | passes, and GitHub judges it |

A release to production stays with a person, and in a coordinated repository the hub gives the one heavy slot of each branch and the order of the runs.
Each refusal names its reason and the way that works: `agent-platform workflow-run rerun` by an admin, or GitHub.
A push run on `develop` of a workflow whose file is named after a release passes: only a dispatched run is judged by its file name.

GitHub names a tag as the `head_branch` of a tag's run, so the device asks for the refs of that name, only for a run that could be a tag's.
A deleted branch is `unknown`, because nothing tells it from a deleted tag.

### 4. Older versions

- `limits.api` 20 says that the hub takes `rerun_target`; towards an older hub the runner re-runs only the task's own runs, as before.
- A runner before this change names no facts and refuses every other run itself; the hub lets its registration pass.
- The previous hub code runs on the migration: its inserts take the default of `outside`, and it ends a queued request outside the list `refused` with `rights_lost` without sending it.

## Consequences

- A re-run may start a deployment of a repository outside the list, when an admin orders it, exactly as on GitHub.
- A session may repeat a failed run on `develop` of a repository outside the list; such a run may publish what it published before.
- `own` is a fact the device names, as before this change (item GA-02 of the [runner inventory](../runner-logic-inventory.md)).
- Every new decision reads the hub's tables only, by index, and no request calls GitHub ([E-87](../KONZEPT.md#e-87), ADR-1191).

## Alternatives considered

- **Put the repository on the hub's list first** (`repo watch add`): it brings the hub's rules on a repository nobody asked to coordinate, only to repeat one run.
- **Read the runs of the repository at GitHub on demand and keep them**: a second way to synchronize beside the mirror, against E-93; the mirror already takes the deliveries of every repository.
- **Judge a session's re-run on the device**: refused by E-76.
