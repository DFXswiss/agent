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
- Scope: only the subscriptions that organization's sessions may use, by the one rule of ADR-788 section 1 (`released_in`, the rows of the organization's figure "net free", ADR-1148 section 1):
  - further records whose use names the organization while their owner is an active member of it;
  - records in the operator's pool while the verified platform log grants the organization the operator's subscriptions and their owner holds the role `operator`;
  - the organization's token files while the log grants it.
- Never in scope: a member's primary record and every further record not released to that organization (private), a record released only to another organization (another tenant), a record released by naming the organization whose owner left it (a record in the operator's pool counts through the grant, as the one rule has it).
- A subscription waits by the rule of "Waiting for your login or check" (`summary.owner_keys`), for its own owner: a record the hub verifies whose need (the device's stored need, else a block by the provider, else an unreadable reading) names a blocker, or a token file that cannot be read.
  A record that does not verify is not counted.
- `200` with `{"status":"ok"|"waiting","checked_at","waiting","causes":[{"cause","blocker","count"}],"oldest_since"}`.
  `causes` are sorted by cause and blocker, the hub's fixed words only.
- The answer names no subscription, label, record ID, owner, member, device or organization.
  The count is organization-wide; which subscription waits is shown only on the protected page "My subscriptions" (`/subscriptions?waiting=1`), behind the hub's login and its unchanged rights, and there only the cases the signed-in person may see (their own subscriptions and, for the role `operator`, the granted token files - never another member's record).
  The monitor links there under the label "Meine Abos" with that note; no view or right is added.
- The job `health.subscription_state` computes the state every 60 seconds in one read transaction with the verified platform state and keeps it in the process; the request reads only that (ADR-1191 section 4).
  No state younger than 300 seconds (the first run after the start not ended, a failed run, a clock that went back): `503 unavailable`.
- Recovery: a subscription leaves the count with the next run after its need is cleared (the device's next reading, a new login); the state returns to `ok` by itself.
