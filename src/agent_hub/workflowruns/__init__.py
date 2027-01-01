"""The hub's start and re-run of permitted GitHub workflows for a user and the user's own agents
(docs/platform/spec/03-api.md section 4.5, contracts/changes/WORKFLOW-RUNS.md).

A session starts and re-runs workflows only on the branch of its own task's pull request, through its operations
`github.workflow_dispatch` and `github.rerun` (ADR-1259). This area is the way of the user's orchestrators - a local
agent and the hosted orchestrator, which are the user (ADR-1528, ADR-1750) - and of the user in person, for what no
task can start: a red light check on develop, staging or main again, and a workflow on the branch of any pull request
the user may write. No heavy suite starts here, on no branch (ADR-4554). The hub itself asks for one thing only: the
failed jobs of a light run that made a branch red without a result, once per commit and workflow (`store.request_red`,
ADR-4983).

- `catalog`: the reviewed list of the workflows, their branches and their inputs, and the hard deny beside it.
- `target`: the one place that decides whether a user may act on a branch or a pull request now.
- `outside`: the re-run in a repository the hub does not coordinate but its installation reaches (ADR-3800): an admin
  of the organization asks, and GitHub judges the run.
- `slots`: at most one run that is no light check at a time per branch, from the hub's own requests and the runs it
  keeps.
- `origin`: whether a run is a branch's or a tag's, by the deliveries the hub keeps; the hub's decision on a session's
  `github.rerun` asks it (`agent_hub.operations.rerun`, ADR-3800).
- `releasebranches`: the release branches of an organization, its setting which the same decision asks (ADR-3800,
  amendment of 2026-12-29).
- `store`: the requests (`hub.workflow_run_request`, those of `outside` in `hub.workflow_run_outside`), checked and
  stored `queued` within the request.
- `sender` and `jobs`: the job `workflowruns.send` claims each request and sends it at most once.
- `routes`: `POST /v1/orgs/{org}/workflow-run-requests`, `GET .../workflow-run-requests/{request}` and
  `GET /v1/orgs/{org}/workflow-runs`.

No request calls GitHub: a run is seen only through the mirror (`hub.gh_workflow_run`, ADR-2032 S4), and a fact the hub
does not hold refuses the request with its reason instead of being read there (KONZEPT E-93).
"""
