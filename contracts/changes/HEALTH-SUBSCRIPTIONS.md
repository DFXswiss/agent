# HEALTH-SUBSCRIPTIONS – `GET /v1/health/subscriptions` counts the subscriptions of one organization that wait for their owner

- New endpoint `GET /v1/health/subscriptions` (anon, section 4.1 of 03-api.md), request `api/health-subscriptions.request.json` (no query parameter), body `api/health-subscriptions.response.json`. No new error code.
- New setting `AGENT_HUB_HEALTH_SUBSCRIPTION_ORG` (03-api.md section 2): the ID of the one organization it counts. Unset: `404 not_found`, as if the route were absent. No caller chooses the organization.
- Scope: only the subscriptions that organization's sessions may use, by the one rule of ADR-788 section 1 (`released_in`, the rows of the organization's figure "net free", ADR-1148 section 1):
  - further records whose use names the organization while their owner is an active member of it;
  - records in the operator's pool while the verified platform log grants the organization the operator's subscriptions and their owner holds the role `operator`;
  - the organization's token files while the log grants it.
- Never in scope: a member's primary record and every further record not released to that organization (private), a record released only to another organization (another tenant), a record whose owner left the organization.
- A subscription waits by the rule of "Waiting for your login or check" (`summary.owner_keys`), for its own owner: a record the hub verifies whose need (the device's stored need, else a block by the provider, else an unreadable reading) names a blocker, or a token file that cannot be read. A record that does not verify is not counted.
- `200` with `{"status":"ok"|"waiting","checked_at","waiting","causes":[{"cause","blocker","count"}],"oldest_since"}`. `causes` are sorted by cause and blocker, the hub's fixed words only.
- The answer names no subscription, label, record ID, owner, member, device or organization: it is anonymous like `GET /v1/health/backup`. Who waits is seen only on the protected page "My subscriptions" of the owner (`/subscriptions?waiting=1`), behind the hub's login and rights; a monitor links there.
- The job `health.subscription_state` computes the state every 60 seconds in one read transaction with the verified platform state and keeps it in the process; the request reads only that (ADR-1191 section 4). `Cache-Control: public, max-age=<s>` with the rest of its 300 seconds. No state younger than 300 seconds (the first run after the start not ended, a failed run, a clock that went back): `503 unavailable`.
- Recovery: a subscription leaves the count with the next run after its need is cleared (the device's next reading, a new login); the state returns to `ok` by itself.
