# WORKFLOW-RUNS – The hub starts and re-runs permitted workflows for a user's orchestrators

Additive contract changes (ADR-027 section 3) of the start and re-run of permitted GitHub workflows by the hub for a user.
Since [ADR-4983](../../docs/platform/adr/4983-the-hub-orders-the-repair-of-a-red-branch.md) the hub stores one re-run of its own for a red branch here too, with `actor_id` null.
The user in person, a local agent of the user and the user's hosted orchestrator ask alike, with the user's rights ([ADR-1750](../../docs/platform/adr/1750-full-parity-of-local-agents-and-the-hosted-orchestrator.md)); the agent of a task's session is refused and keeps `github.workflow_dispatch` and `github.rerun` ([ADR-1259](../../docs/platform/adr/1259-sessions-start-allowed-workflows.md)).
The hub checks a request on its own facts, stores it and answers at once; its job `workflowruns.send` sends it to GitHub outside the request and at most once.
There is no switch.
Amended on 2026-12-28 by [ADR-3800](../../docs/platform/adr/3800-re-run-of-workflow-runs-in-every-repository.md): section "Outside the coordinated repositories".

An older client never names a new route.
An older hub answers `404 not_found` on them, and the agent tool passes that on.
Every refusal uses an existing code; a `409 conflict` names its `detail.reason`, and with `run_active` also `run_id` or `request`, what holds the slot of the branch.
`common.json#/$defs/error` gains these two keys of `detail` and the new values of `detail.reason`, each described there; `403 forbidden` names the missing right as `org_admin` or `wg_write`.

## Endpoints (`api/INDEX.json`, owner `WORKFLOW-RUNS`)

| Endpoint | Name | Right |
|---|---|---|
| `POST /v1/orgs/{org}/workflow-run-requests` | `org-workflow-run-requests-post` | org:member, and the target's |
| `GET /v1/orgs/{org}/workflow-run-requests/{request}` | `org-workflow-run-request` | org:member |
| `GET /v1/orgs/{org}/workflow-runs` | `org-workflow-runs` | org:member |

- The target's right: org:admin for develop, staging and main; for the branch of an open pull request org:admin, or wg:write in a workgroup of a task the pull request is linked to.
- On the branch of a pull request every start and re-run also needs the clean Review 1 of its current head (`review1_missing`), at the request and again right before the hub sends it: GitHub runs the workflow file of the branch, which the branch may have changed.
  The review counts only while the hub's pull reader and its mirror name the same open pull request at the same head and both are current: else `not_the_head`, `no_open_pull` or `head_unknown`.
  A push of the branch to another commit whose delivery the hub received holds the branch as `head_unknown` until a read of the pull reader that began more than five minutes after it still names the reviewed head.
  GitHub may show an earlier read the old head.
  A push the hub does not know yet at the last check is not covered (ADR-1259).
- Right before the call, once it holds its token, the hub judges the claimed request once more as a whole: the right, the repository, the pull request with its base and head, the slot of the branch and the exact attempt of a re-run.
  What no longer applies ends `refused` with the reason of that judgement, audited like every refusal, and nothing is sent (ADR-1259 names what this check cannot see).
- A re-run keeps the inputs of its run: of a workflow that takes inputs only a run no dispatch made, or one the hub itself started, runs again (else `inputs_unknown`).
- An orchestrator's start or re-run on the branch of a pull request that another orchestrator of the user leads is `409 conflict` `led_by_other` ([ORCHESTRATOR-CLAIM](ORCHESTRATOR-CLAIM.md)), and a stored request ends `refused` with it when the lead changed before it is sent; develop, staging and main have no lead.
  Since [ADR-5431](ADR-5431.md) both hold only for an orchestrator whose agent has no full access.
- `api/org-workflow-run-requests-post.request.json` / `.response.json`: `{action: "start", repo, workflow, branch, idempotency_key}` or `{action: "rerun", repo, run_id, all?, idempotency_key}` → the request.
  A field of the other action is refused (`400 request_invalid`), also with the value `null`.
- `api/org-workflow-run-request.request.json` / `.response.json`: → the request with its state, reason and the run it made.
- `api/org-workflow-runs.request.json` / `.response.json`: query `repo`, `branch` → `{repo, workflows, runs, current, cut, outside}`, the permitted workflows and at most 30 kept runs, newest first.
- Fixtures: `valid` and `invalid` of every request and response.

## Outside the coordinated repositories (ADR-3800)

The same three routes serve a repository the hub does not coordinate, once the organization's GitHub installation reaches it (`hub.installation_reach`).

- `POST …/workflow-run-requests` with `action` `rerun`: an admin of the organization re-runs any run of any branch, its failed jobs or with `all` every job.
  GitHub judges the run: its refusal ends the request `refused` with `http_<status>`, for example `http_404` for a run it does not know and `http_403` for one it does not run again.
  The reviewed list, the hard deny, Review 1 and the slot of the branch hold only the repositories the hub coordinates.
- With `action` `start`: `409 conflict` with the new `detail.reason` `start_outside`.
- `GET …/workflow-run-requests/{request}`: only the user who asked and an admin of the organization; everybody else gets `404 not_found`, as for an unknown ID.
- Everybody but an admin gets `403 forbidden` `org_admin`, whether the installation reaches the repository or not; an admin gets `404 not_found` for one it does not reach.
- `GET …/workflow-runs`: the runs GitHub's deliveries named, `workflows` empty, for an admin of the organization.
  The hub reads nothing at GitHub for it (KONZEPT E-93), so an older run may be missing; the re-run takes its ID all the same.
  `current` is true only while the hub compared every webhook it expects with GitHub's list of deliveries within the last 90 seconds and knows of no missing delivery of a run: since the oldest shown run with `cut` true, else since that comparison began.
  An App without a webhook is passed over.
  It does not rule out a delivery that GitHub lists late, never or in a form the hub does not read, nor one lost right before a webhook was removed.
- A stored request also ends `refused` with `repository_kept` (the hub coordinates the repository by then), `rights_lost` or `run_changed` (the mirror holds a newer attempt than at the request).
- Every answer names the new required field `outside`; of a request with `outside` true `workflow`, `branch` and `head_sha` are null while the hub's mirror holds none of the run.
  Its `run` is always null: no fact the hub keeps says which attempt the request made, since the next one can be somebody else's.
  `GET …/workflow-runs` shows the run at its newest attempt.
  An older client ignores the field and prints an empty workflow; no older client could ask for such a request.
- `idempotency_key` names one request of a user over all repositories of the organization, coordinated or not.

## Audit

- New audit action `pr.workflow_run` (`{event, action, reason}`: `requested`, `sent`, `refused` with result `denied`, `unsettled` with result `failed`), with the user and the acting agent; no repository, workflow or branch name.
- The reads `read.org.workflow_runs` and `read.org.workflow_run_request`, each with fixtures.

## Storage

- New table `hub.workflow_run_request` (migration `20261226100904_workflow_run_request`), its row history kept per organization, in the organization's backup; the hub deletes no row.
- New table `hub.workflow_run_outside` (migration `20261228190500_workflow_run_outside`): the requests with `outside` true, kept and backed up like the others.
  They stand apart because only who asked and the admins read them; a hub before ADR-3800 never names the table, so after a rollback it neither shows nor sends one.
  A trigger on both tables (`workflow_run_key`) refuses a key the other one holds, also when that hub writes it: it answers `503 unavailable` then and stores nothing.
- `hub.gh_workflow_run` gains three indexes (migration `20261226100903_github_mirror_run_branch`) on the columns of `20261226095416_github_mirror_run_origin`: a branch is the repository's own only when `head_repository_id` is its ID.
