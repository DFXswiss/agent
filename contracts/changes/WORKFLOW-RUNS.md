# WORKFLOW-RUNS – The hub starts and re-runs permitted workflows for a user's orchestrators

Additive contract changes (ADR-027 section 3) of the start and re-run of permitted GitHub workflows by the hub for a user.
The user in person, a local agent of the user and the user's hosted orchestrator ask alike, with the user's rights ([ADR-1750](../../docs/platform/adr/1750-full-parity-of-local-agents-and-the-hosted-orchestrator.md)); the agent of a task's session is refused and keeps `github.workflow_dispatch` and `github.rerun` ([ADR-1259](../../docs/platform/adr/1259-sessions-start-allowed-workflows.md)).
The hub checks a request on its own facts, stores it and answers at once; its job `workflowruns.send` sends it to GitHub outside the request and at most once.
There is no switch.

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
- `api/org-workflow-run-requests-post.request.json` / `.response.json`: `{action: "start", repo, workflow, branch, idempotency_key}` or `{action: "rerun", repo, run_id, all?, idempotency_key}` → the request.
  A field of the other action is refused (`400 request_invalid`), also with the value `null`.
- `api/org-workflow-run-request.request.json` / `.response.json`: → the request with its state, reason and the run it made.
- `api/org-workflow-runs.request.json` / `.response.json`: query `repo`, `branch` → `{repo, workflows, runs, current, cut}`, the permitted workflows and at most 30 kept runs, newest first.
- Fixtures: `valid` and `invalid` of every request and response.

## Audit

- New audit action `pr.workflow_run` (`{event, action, reason}`: `requested`, `sent`, `refused` with result `denied`, `unsettled` with result `failed`), with the user and the acting agent; no repository, workflow or branch name.
- The reads `read.org.workflow_runs` and `read.org.workflow_run_request`, each with fixtures.

## Storage

- New table `hub.workflow_run_request` (migration `20261226100904_workflow_run_request`), its row history kept per organization, in the organization's backup; the hub deletes no row.
- `hub.gh_workflow_run` gains three indexes (migration `20261226100903_github_mirror_run_branch`) on the columns of `20261226095416_github_mirror_run_origin`: a branch is the repository's own only when `head_repository_id` is its ID.
