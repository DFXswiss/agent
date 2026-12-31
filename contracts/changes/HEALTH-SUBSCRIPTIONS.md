# HEALTH-SUBSCRIPTIONS – `GET /v1/health/subscriptions` counts the subscriptions of one organization that wait for their owner, for the internal monitor only

- New endpoint `GET /v1/health/subscriptions` (section 4.1 of 03-api.md), request `api/health-subscriptions.request.json` (no query parameter), body `api/health-subscriptions.response.json`.
  No new error code.
- Access: no session and no signature at the pipeline (`anon` in `INDEX.json`), but the route answers only the internal monitor that holds the dedicated read-only token: `Authorization: Bearer <token>` whose SHA-256 equals `AGENT_HUB_HEALTH_SUBSCRIPTION_TOKEN_SHA256`, compared in constant time.
  A request without it, with another scheme, with a wrong token or with one of more than 512 characters is `401 unauthorized` with `WWW-Authenticate: Bearer`, checked before anything of the state is read (so neither the counts nor whether a state is fresh leak).
  Every answer carries `Cache-Control: no-store`.
- New settings (03-api.md section 2): `AGENT_HUB_HEALTH_SUBSCRIPTION_ORG`, the ID of the one organization it counts, and `AGENT_HUB_HEALTH_SUBSCRIPTION_TOKEN_SHA256`, the SHA-256 of the token in 64 lower-case hex.
  Both or neither: without them the route is `404 not_found`, as if absent; one without the other, or a malformed value, stops the start of the hub (fail closed).
  The hub holds only the hash; the token lives only in the deployment environment of the reading monitor, never in a repository, a log or an answer.
  No caller chooses the organization.
- Scope: only the subscription records that organization owns itself (ADR-1892), the records the page "My subscriptions" lists to every admin of the organization under "Waiting for your login or check" (`owner_requests` of `GET /v1/orgs/{org}/subscriptions`, `summary.org_owner_keys`).
  Since the amendment of ADR-1882 of 2026-12-25 these are the records of both agent programs, those of the second one while `multi_agent` is on.
  So the organization's admins can always clear the count themselves (owner decision of 2026-12-23).
- Never in scope: every record of another owner, also a member's record released to the organization's sessions by name or through the operator's pool (shown only to that member).
  The operator's token files, also while the verified platform log grants them to the organization (shown only to the role `operator`).
  Every record of another organization (another tenant).
- A subscription waits by the rule of that list and of the admins' tile "Needs a decision" (`summary.owner_keys`, `summary.org_requests`): a record the hub verifies whose need (the device's stored need, else a block by the provider, else an unreadable reading) names a blocker.
  A record that does not verify is not counted.
- `200` with `{"status":"ok"|"waiting","checked_at","waiting","causes":[{"cause","blocker","count"}],"oldest_since"}`.
  `causes` are sorted by cause and blocker, the hub's fixed words only.
- The answer names no subscription, label, record ID, owner, member, device or organization.
  Which subscription waits is shown only on the protected page "My subscriptions" (`/subscriptions?waiting=1`), behind the hub's login and its unchanged rights, where every admin of the organization sees each case of the count.
  The monitor links there under the label "Meine Abos"; no view or right is added.
- The job `health.subscription_state` computes the state every 60 seconds, and since ADR-4753 at once after a stored change it depends on, in one read transaction with the verified platform state and keeps it in the process; the request reads only that (ADR-1191 section 4).
  No state younger than 300 seconds (the first run after the start not ended, a failed run, a clock that went back): `503 unavailable`.
- Recovery: a subscription leaves the count with the next run after its need is cleared (the device's next reading, a new login); the state returns to `ok` by itself.
