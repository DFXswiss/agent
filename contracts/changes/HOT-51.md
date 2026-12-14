# HOT-51 – contract changes

ADR-027 section 3 (additive: every message that was valid stays valid).
The platform starts a main session again that
failed for a reason of its own, and a watchdog ends a session that stays too long in a transitional state (ADR-371).

## Enums

- `enums/session-failure-reasons.json` (and `common.json#/$defs/session_failure_reason`): `stalled` - the hub ended the
  session because it stayed in a transitional state (`requested` on a device, the start chain, `resuming`,
  `stopping`) longer than its maximum duration.
  Only the hub writes it.
- `enums/task-states.json` (and `common.json#/$defs/task_waiting_reason`): scheduling reason `recovering` with the
  category `interrupted` - the hub's automatic next attempt after a failure the platform is responsible for waits for
  its time.
- `enums/audit-actions.json`: `session.recovered` (detail `audit/session.recovered.json`: `from_session`, `cause`,
  `attempt`, `attempts`, `not_before`) and `session.recovery_exhausted` (detail
  `audit/session.recovery_exhausted.json`: `cause`, `attempts`), both written by the hub.

## Browser API

Producer: the hub; consumers: web, `agent-platform`.

- `api/objects.json#/$defs/session_row`: optional `recovery_of` (session ID or null), `recovery_cause` (a session
  failure reason or null) and `recovery_attempt` (integer from 1, or null).
  Older hubs leave them out; a client treats a
  missing field as null.

## Guest

The guest bundles `common.json#/$defs/session_failure_reason` (its journal record `failed`), so its contract digest
changes and the guest version records it (HOT-23).
The guest itself never writes `stalled`; an older guest is not
affected.
Roll-out: hub first.
