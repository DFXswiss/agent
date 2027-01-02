"""The release gate of DFXswiss/agent (ADR-1821): one approval with an allowlisted approval key on the release pull
request `staging` -> `main` is the single merge order.

- `text`: the strict parser of the release text `dfx-agent-release-v1` and its request ID.
- `targets`: the reads of the sealed mailbox of ADR-849 (`agent_hub.deploy.targets`, `hub.deploy_entry`): the device
  signing key of a deploy target and the metadata of its proposal entries.
- `facts`: the hub's facts of the release pull request (GitHub's computed merge and the head of `main`), read in the
  background by the job `release.facts` and compared inside a request.
- `gate`: the verification of an approval and the merge executor's check right before its write.
- `approvals`, `routes`, `models`, `jobs`: the routes `/v1/workgroups/{wg}/release-approvals` (feature
  `merge_requests`) and the job (feature `merge_requests`, with the shared credential provider of DFX Agent's App).
- `rollout`, `cli`: the runner devices in the rollout of a release (ADR-075 addendum 12), `agent-hub release ...`.
- `canary`: the canary task of a rollout on one closed device (section 13); its hold in the scheduler is
  `agent_hub.scheduler.canary`.
- `review_page`, `review_runs`: the release review and the security review a person starts on the page of the release
  pull request, of every core repository (`GET /v1/orgs/{org}/release-reviews`, `GET /v1/me/release-reviews`,
  `release_review` of `POST /v1/tasks`); `review_close`: the task of a replaced one, closed by
  the job `release.review_close`; `totals`: the stored totals of these reads, counted by the job `release.totals`.
- `record_status`: the results of those reviews as commit statuses on the release head, which the release gates read.
- `update`: the update of one closed device by its own update service (section 14).
"""
