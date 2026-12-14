# LOKI-02 – contract changes

ADR-027 section 3 (additive).
Decision: ADR-775 section 3 (the hub holds starts of a task that read production logs
outside the permitted model access, also across devices); follow-up of LOKI-01.

## API (`api/`)
- `POST /v1/device/loki/claim` (`device:session`): the device claims a start or resume of its session on a model
  access outside the permitted one before it makes it, with its outbox position at that moment; the answer is `{granted}` (`device-loki-claim.*`).
  The hub
  decides under the lock of the log query's admission: `granted` false while a log query of the task answered or is
  open, else the claim is recorded and the hub runs no log query of the task until it has received a report of the
  session.
  A session that is not the device's, unknown or ended is `404 not_found`.
- `GET /v1/device/state`: new field `outside_claims` (`{api: 1}`), sent while the hub may place sessions of one task
  on several devices (`AGENT_HUB_CAPACITY_MOVE`) and holds a login at the log store.
  A runner of this change claims
  only then; an older runner ignores it, so the condition of ADR-775 section 3 holds only once every runner has this
  change.

## Audit
Hub action `loki.claim` (group `operation`, detail `{granted}`, the session as target and actor): result `ok`
for a granted claim, `denied` for one refused because the task read production logs.

## Hub store
Hub migration `0108_outside_claims`: `hub.session.outside_claimed_at` and `outside_claim_position` (additive).
The
hub clears the position when it applies a `session_transition` of the session that changes its state, other than
`resuming`, from a higher outbox position (a report of the current state again stores no access and closes nothing;
no change of the item's contract).
