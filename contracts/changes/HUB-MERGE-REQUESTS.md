# HUB-MERGE-REQUESTS – contract of the merge requests and merge policies (client side, proposal)

ADR-027 section 3 (additive).
Follows [ADR-1433](../../docs/platform/adr/1433-merging-is-the-hubs-work-merge-orders-of-a-person.md) (merging is the hub's work) and [ADR-1316](../../docs/platform/adr/1316-hub-work-runs-only-on-the-hub.md) (coordination on the hub only).
Status: proposal of part 4 of the hub-only merge series (web client and agent tool), written before the hub's routes exist.
Part 2 of the series (the hub's authorization and single merge executor) owns the routes, the rights, the tables, the audit and the JSON schemas in `contracts/api/`.
Where part 2 decides a name or a form differently, part 2 wins and the clients follow in this pull request before its switch goes on.

## What the clients do and do not do

- The web client and the agent tool call the Agent API only (`/v1/...` of the hub, signed as every other call).
- They never call GitHub, never read a pull request at GitHub, and never offer a GitHub merge, approval, label or command.
- They decide nothing: every state, reason, right and progress step is the hub's answer, shown as the hub sent it (KONZEPT E-58).
- A control a person may not use is not shown; the hub refuses it again whatever the client shows.
- Everything is behind the feature switch `merge_requests` of `src/agent_hub/features.json` (`features.merge_requests` of `GET /v1/config`), which ships off in every environment.

## Objects

### `merge_target`

The exact target a person confirms before a request, served from the hub's own state of the pull request (ADR-1137), never read from GitHub inside the request.

- `repo`: `owner/name`.
- `number`: the pull request number.
- `base`: the base branch.
- `head_sha`: the 40 hex digits of the head the hub holds.
- `route`: `feature` (into the default integration branch) or `release` (`develop` -> `staging`, `staging` -> `main`, or the repository's release rule where it has no `staging`).
- `pr_state`: `open`, `closed` or `merged`.
- `draft`: boolean.
- `read_at`: the time the hub's state of the pull request was read.
- `may_request`: boolean, whether the caller holds a grant that covers this target now.
- `refusal`: null, or the reason code (below) why the caller may not request it.
- `open_request`: null, or the ID of the open merge request of this pull request.

### `merge_request`

- `id`: UUIDv7.
- `wg_id`, `repo`, `number`, `base`, `head_sha`, `route`: the pinned target; a request never follows a new head.
- `requested_by`: the user ID of the person, or null for a request the hub made under an unattended policy.
- `requested_at`, `updated_at`: times.
- `decided_by`: `person` or `policy`.
- `policy`: null, or `{id, version}` of the policy the request was decided under.
- `state`: one of `received`, `queued`, `checking`, `merging`, `merged`, `denied`, `withdrawn`, `stale`, `failed`.
- The final states are `merged`, `denied`, `withdrawn`, `stale` and `failed`; a final request never changes again.
- `reasons`: a list of `{code, detail?}`, the hub's order; empty while nothing holds the request.
- `progress`: a list of `{step, state, at}`, steps `authorized`, `revalidated`, `queued`, `merging`, `verified`, each `pending`, `running`, `done`, `failed` or `skipped`.
- `merged_sha`: null, or the commit GitHub reported for the merge.
- `can_withdraw`: boolean, the hub's answer whether the caller may withdraw it now.

### `merge_request_event`

One row of the decision history, oldest first, never deleted (rule E-66).

- `at`: time.
- `event`: `requested`, `confirmed`, `queued`, `revalidated`, `denied`, `withdrawn`, `stale`, `merging`, `merged`, `failed`, `frozen`, `unfrozen`.
- `actor_kind`: `person`, `policy` or `hub`.
- `actor_id`: the user ID of a person, else null.
- `policy`: null, or `{id, version}`.
- `head_sha`: the head the event judged.
- `reason`: null, or a reason code.

### `merge_policy`

A scoped rule of an organization, set and ended only by a person with the separate right `org:merge_policy`.
No policy is implied: without a policy that covers a target nobody may request its merge, and nothing merges unattended.

- `id`: UUIDv7; `version`: an integer that grows with every change; a request records the version it was decided under.
- `wg_id`, `repo`, `base`: the scope; one repository and one base per policy, never a wildcard.
- `kind`: `grant` (the named persons may request merges) or `unattended` (the hub merges the named persons' pull requests without a request once every condition holds).
- `persons`: a non-empty list of user IDs.
- `release`: boolean; a release route is covered only by a policy whose `release` is true, and never by `unattended`.
- `until`: null, or the end time.
- `set_by`, `set_at`, `ended_by`, `ended_at`.

## Routes

- `GET /v1/workgroups/{wg}/merge-target?repo=&number=` (`wg:read`): `merge_target`.
- `POST /v1/workgroups/{wg}/merge-requests` (`wg:read` and a grant; body `{repo, number, base, head_sha}`): `201 {merge_request}`.
- The hub refuses a body whose `base` or `head_sha` is not its current target with `409 target_moved` and the current `merge_target` in `detail`.
- The hub refuses a second open request of the same pull request with `409 duplicate` and the open request's `id` in `detail`.
- `GET /v1/workgroups/{wg}/merge-requests?state=open|ended&repo=&number=&limit=&cursor=` (`wg:read`): `{items, next_cursor}`, newest first, `limit` 1-50.
- `GET /v1/workgroups/{wg}/merge-requests/{id}` (`wg:read`): `{merge_request, history, history_cut}`, `history` at most the newest 200 events, `history_cut` true when older ones were left out.
- `POST /v1/workgroups/{wg}/merge-requests/{id}/withdraw` (the requester, or `org:merge_policy`; empty body): `{merge_request}`; a final request `409 final`.
- `GET /v1/orgs/{org}/merge-policies?wg=` (`org:read`): `{policies, cut, can_manage}`, every open policy and the newest 100 ended ones; `can_manage` is whether the caller holds `org:merge_policy`.
- `POST /v1/orgs/{org}/merge-policies` (`org:merge_policy`; body `{wg_id, repo, base, kind, persons, release, until?}`): `201 {policy}`.
- `POST /v1/orgs/{org}/merge-policies/{id}/end` (`org:merge_policy`; empty body): `{policy}`.

Every route answers within 100 ms at the hub (ADR-1191); the clients show what an answer holds and never wait inside it for GitHub.
Live progress is the client reading `GET .../merge-requests/{id}` again while the request is not final, at most every 5 seconds and only while the page is visible.

## Reason codes

The clients have a text in `de` and `en` for each code; an unknown code is shown as "another reason" with the code on request.

- Who may ask: `not_member`, `no_grant`, `grant_ended`, `policy_changed`, `release_not_granted`, `cross_tenant`, `frozen`.
- The target: `target_moved`, `head_moved`, `base_moved`, `closed`, `draft`, `fork`, `not_core`, `duplicate`, `concurrent`.
- The conditions of a merge (ADR-695, ADR-1153, ADR-1276): `review1`, `review2`, `checks`, `release_gate`, `conflict`, `protected_path`, `merge_method`, `changes_requested`, `pr_text`.
- The execution: `github_unavailable`, `rate_limited`, `merge_refused`, `verify_failed`, `withdrawn`.

## Errors the clients name

- `403 forbidden`: the caller lacks the right of the route.
- `403 grant_missing`: the caller holds no grant for the target (also `merge_target.refusal`).
- `404 not_found`: unknown request or policy, or the feature is off.
- `409 target_moved`, `409 duplicate`, `409 final`: as above.
- `400 request_invalid` with `pointers`: a field out of form.
