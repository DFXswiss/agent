# HUB-MERGE-REQUESTS – the clients of merge requests, merge grants and the merge freeze

ADR-027 section 3 (additive).
The routes, rights, tables, audit and JSON schemas are those of ADR-1660 (pull request #1660, part 2 of the hub-only merge series), which owns them.
This file names what the web client and the agent tool (part 4, pull request #1659) read and send, and what they still need from part 2.
Where #1660 decides a name or a form differently, #1660 wins and the clients follow before the switch goes on.

## What the clients do and do not do

- The web client and the agent tool call the Agent API only (`/v1/...` of the hub, signed as every other call).
- They never call GitHub, never read a pull request at GitHub, and never offer a GitHub merge, approval, label or command.
- They decide nothing: every state, reason and right is the hub's answer, shown as the hub sent it (KONZEPT E-58).
- A control a person may not use is not shown; the hub refuses it again whatever a client shows.
- Everything is behind the feature switch `merge_requests` of `src/agent_hub/features.json` (`features.merge_requests` of `GET /v1/config`), which ships off in every environment.
- A session never asks for a merge, never sets or revokes a grant and never freezes: the agent tool refuses these commands in session mode (`agent_platform.relay`), and ADR-1660 refuses the routes to a session's agent.

## The exact target

- The target a person confirms is the hub's own row of the pull request, `GET /v1/orgs/{org}/pulls/{owner}/{name}/{number}` (ADR-1137): `base`, `head_sha`, `state`, `draft` and `read_at`.
- The clients send a request only when the base and the full head the person confirmed are exactly that row's, the pull request is open, and a release base (`staging`, `main`) was confirmed as a release.
- The hub checks all of it again (ADR-1660 section 2) and pins the request; a moved head is `409 conflict` with the reason `stale_head`.

## Routes the clients call

- `POST /v1/workgroups/{wg}/merge-requests` with `{repo, number, base, head_sha, idempotency_key}`; the agent tool makes a new key per command unless `--key` repeats one, the web client one per confirmation.
- `GET /v1/workgroups/{wg}/merge-requests`: `{requests, cut}`.
- `POST /v1/workgroups/{wg}/merge-requests/{request}/cancel` with an empty body.
- `GET /v1/workgroups/{wg}/merge-grants`: `{grants, cut}`.
- `POST /v1/workgroups/{wg}/merge-grants` with `{person_id, repo, base, release, until?}`.
- `POST /v1/workgroups/{wg}/merge-grants/{grant}/revoke` with an empty body.
- `GET /v1/orgs/{org}/merge-freeze` and `PUT /v1/orgs/{org}/merge-freeze` with `{frozen, reason?}`.

## Fields the clients read

- A request: `id`, `repo`, `number`, `base`, `head_sha`, `reason`, `cancel_requested`, `created_at` and `updated_at`.
- Who asked a request: `actor_kind` (`person` or `hub`), `actor_id` (a person's only) and `origin` (`api`, `auto_merge`, `merge_order`, `coordinator`).
- Its `state`: `queued`, `running`, `merged`, `refused`, `failed` or `cancelled`; `merge_sha` names the merge commit of a merged one only.
- A grant: `id`, `person_id`, `repo`, `base`, `release` (true exactly for a release base), `until`, `set_by`, `set_at`, `revoked_by`, `revoked_at`.
- The freeze: `frozen`, `reason`, `set_by`, `set_at`.
- Fields the clients do not know are kept and not shown, so a later field of #1660 breaks no client.

## What the clients still need from #1660

- `GET /v1/workgroups/{wg}/merge-requests/{request}` with `{request, history}`: the request and its transitions oldest first, each `{at, state, actor_kind, actor_id, reason, attempt}` from the audit `pr.merge_request`; this is the decision history and the live progress of the views.
- The names of the grant routes above, which ADR-1660 audits (`workgroup.merge_grant`, `workgroup.merge_grant_revoke`) but does not name yet.
- Whether the grant routes need `org:admin` or a separate right: the task of part 4 asks for scoped policy management that is privileged separately from the other admin rights, and ADR-1660 section 1 names `org:admin`; the owner decides.
- A field that says whether the caller may set grants and freeze (`can_manage`), so a client shows those controls exactly to whom the hub allows them, whichever right it is.
- The reason codes of ADR-1660 as a closed list in `contracts/enums/`; the clients have words for each, and an unknown code is shown as "another reason" with the code on request.
  - Before a request is taken: `no_grant`, `stale_head`, `base_mismatch`, `not_open`, `frozen`, `duplicate`, `idempotency_mismatch`.
  - Before the write: `rights_lost`, `grant_revoked`, `policy_changed`, `assessment_failed`, `assessment_unavailable`, `cancelled`.
  - While it waits or fails: `executor_unavailable`, `attempts_exhausted`.

## Live progress

- Live progress is the client reading `GET .../merge-requests/{request}` again while the request is `queued` or `running`, every 5 seconds, only while the page is visible, and never GitHub.
- Every route answers within 100 ms at the hub (ADR-1191), measured there; a client never waits inside an answer for GitHub.
