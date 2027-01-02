# ADR-1006: Retiring a device that will not return

Status: Accepted (2026-12-12; order of the owner).
Amends ADR-087 (a retired device counts as failed at once, and its
sessions end also when no other device can take them), ADR-075 addendum 11 (the operator's second device control next
to the pause) and the projections of the platform log (`device_certify` and `device_decertify` leave a retired device
as it is).
Behind the feature switch `device_retirement` (ADR-906 §11).
Amended by [ADR-5845](5845-a-device-is-retired-online-or-offline.md) (2027-01-02): a device is retired online or offline, and an admin of the organization that owns it may retire it too.
§2 and, in the contract, C2 (the right, check 7, the error `409`, the effects, the answer), C8, C9, C10 and C11 apply as amended there.

- [KONZEPT](../KONZEPT.md): [E-66](../KONZEPT.md#e-66), [E-62](../KONZEPT.md#e-62), [E-76](../KONZEPT.md#e-76), [E-78](../KONZEPT.md#e-78), [E-50](../KONZEPT.md#e-50)
- Deviates from DESIGN.md: no
- Summary: A platform operator retires a device that will never come back with one call, `POST /v1/platform/devices/{device}/retire` (CLI `agent-platform device retire`, a confirmed action on the web page of the device).
  The hub marks the device (`state = removed` plus `retired_at`, `retired_by`, `retire_reason`; the row stays, E-66), refuses its key from then on (`401 key_revoked`, already the rule for `removed`), ends its sessions through the device-failure path without waiting, marks its VMs deleted, fails its open device requests, revokes its DFX key and writes the audit row `device.retire`.
  It disappears from the platform overview and from every device list.
  What the hub cannot sign is said plainly and handed to whoever holds the key: the platform root decertifies a retired platform device in the platform log, and an admin of the owning organization removes a retired org device from the membership log with the key rotation it owes; until then the hub refuses the device anyway.

(Numbered after its pull request, `adr/README.md`.)

## Context

The owner wants a permanent, documented way to retire a device that will never return: it disappears from the
platform overview and from every device list, its VMs and sessions are ended and cleaned up, its keys are revoked, it
cannot connect again without a new enrollment, and the action is audited.
Two real cases: devices of an organization
(kind `org`) that are offline for good, one of them in an organization the operator is no member of.

What exists today (checked at `c9c329a`, the base of this pull request):

- **No way for an operator.**
  `PUT /v1/platform/devices/{device}/pause` only closes a device for new sessions
  (`agent_hub.platform.pause`).
  `agent-platform device unassign` and the web's "Unpair" (`unpairPlan`,
  `web/src/core/org/devices.ts`) are org-log batches an org admin signs.
  `agent-platform device remove
  --this-computer` unpairs the computer the command runs on.
  `agent-hub platform decertify` (root key file) appends
  `device_decertify` for a platform device only.
- **The device row** is `hub.device` (migration `0001_hub`, columns of 02-data-model.md §2.1).
  Its `state` already
  has the value `removed`, which no code writes.
  Every reader already treats it as gone: the platform overview
  (`agent_hub.platform.fleet`, `state <> 'removed'`), the pause (`404 not_found`), the scheduler health
  (`agent_hub.scheduler.health.PRESENT`), and the signature gate (`agent_hub.device.keys.REVOKED_STATES`:
  `401 key_revoked`).
  Every other reader requires `state = 'active'`: the workgroup's devices and candidates
  (`agent_hub.workgroups.read`), the placement (`agent_hub.placement.service.is_candidate`), the scheduler
  (`agent_hub.scheduler.load`), the devices of `GET /v1/me/devices` (`agent_hub.credentials.eligibility`), the
  central executors (`agent_hub.central.store`), the platform-key recipients, the DFX keys
  (`agent_hub.models.dfx._SERVING`) and the webhooks.
  Only `GET /v1/orgs/{org}/devices` (`org_devices`) lists every
  active device member of the org with whatever state it has.
- **Where devices are listed for people.**
  The platform overview (`GET /v1/platform/fleet`; web `/platform/fleet`,
  `/platform/fleet/all`, `/platform/fleet/:device`; CLI `platform fleet`), the org device list (`GET
  /v1/orgs/{org}/devices`; web `/o/:org/devices`; CLI `device list`), the workgroup (`GET /v1/workgroups/{wg}`), the
  candidates, `GET /v1/me/devices` and the monitoring overview (`GET /v1/monitoring/overview`, which takes its devices
  from `org_devices`).
  The org device lists of the web and the CLI are built from the **verified membership log**;
  the hub's list only adds presence and figures, and once the hub's list is complete every device of the log is shown
  (06-web.md §7.3).
  So the hub alone cannot take a device out of an organization's own list while the log still
  names it.
- **Sessions of an offline device.**
  The job `failover.sweep` (ADR-087, `agent_hub.failover.sweep`) treats a device
  as failed once it is offline for `AGENT_HUB_DEVICE_FAILOVER_SECONDS` (default 300): it interrupts its sessions and
  moves the task to another device (successor with `failover_of`, the last instruction repeated), ends subagents and
  sessions of closed tasks `stopped` with `device_failed` and their operations `failed` with `device_failed`.
  A task
  whose main session finds no other device **waits**, which for a device that never returns is for ever.
- **The device's credentials.**
  The device signs every request with its Ed25519 key (`device.<32 hex>`); the gate
  resolves it in `hub.device` and refuses `decertified` and `removed` devices, disabled principals and org devices no
  longer active in their org with `401 key_revoked` (`agent_hub.device.keys.resolve_device`).
  The device WebSocket
  ends on the hint `decertified` (`agent_hub.stream.ws`).
  A new enrollment under a known device ID is `409
  id_conflict` (`agent_hub.device.enroll`).
  Further grants bound to a device: the per-device DFX keys (`hub.dfx_key`,
  revoked when the device no longer serves, `agent_hub.models.dfx.plan`), open device requests (`hub.device_request`),
  the platform-key wraps and `CK` seals of a platform device (04-crypto.md §4.15), a central certificate (valid only
  for an `active` device) and the workgroup and org keys a device holds through the membership log.
- **What the logs demand when a device leaves** (04-crypto.md §4.7, §4.8, §4.15, §5.10):
  - an org device leaves an organization only by a `remove {subject: device}` entry of the membership log, appended by
    an **admin of that organization** and signed with the admin's key, in one atomic batch with one `rotate` per
    element of R (every workgroup the device could read and the org scope) and the wraps of the new epochs; the users
    whose `CK` the device was eligible for rotate their `CK`.
    The hub computes R itself and refuses any other batch;
  - a platform device is decertified by `device_decertify` in the platform log, signed by the **platform root**.
    The
    hub then marks every affected org `rotation_pending`; the admins' browsers unassign the device and rotate (06-web.md
    §11 job 4); the platform key needs a new epoch (an epoch is usable only while no `device_decertify` follows it),
    and every `CK` the device sealed as wrapper is dropped by the readers;
  - the admins' rotation job acts only on what the verified logs owe: "a hub cannot make a browser rotate or unassign
    anything the logs do not owe" (`web/src/core/jobs/rotation.ts`).
- **The runner** already tears itself down on a signed, confirmed `401 key_revoked` (05-runner.md §3.5,
  `agent_runner/assignments/teardown.py`: every session stopped, every workgroup VM deleted, every scope key
  deleted, `device_revoked` persisted); a verified org-log `remove` of the device is `device_removed`, the only signal
  on which an own device uninstalls itself.

A platform operator holds the platform role `operator` (a user, `platform:operator`); that is neither the platform
root nor an admin of any organization.
The platform cannot sign a membership-log entry of an organization, and the
hub holds no signing key of any principal.

## Decision

### 1. Retirement is a mark the hub sets and never undoes

A retired device keeps its row (E-66).
The hub sets `state = 'removed'` - the existing value every reader already
treats as gone - and stores who retired it, when and why in three new columns (`retired_at`, `retired_by`,
`retire_reason`).
Retirement is final for the device ID: no route clears it, a trigger refuses any change of a
retired row's mark or state, and the projections of the platform log leave a retired device alone.
The machine can
only come back as a new device: new identity, new invitation, new enrollment.

### 2. Who may retire

A **platform operator** (`platform:operator`), for every device of the platform overview: platform devices and the
devices of every organization, also of an organization the operator is no member of.
This is the platform's own
control over what may connect to it, the same reach as the pause; it reads and decrypts nothing of the organization.
An org admin keeps the org's own way for its devices ("Unpair", `member remove`), which already removes a device
completely.

Superseded by [ADR-5845](5845-a-device-is-retired-online-or-offline.md): until then only an **offline** device could be retired (`409 conflict`, reason `device_online`), and only by a platform operator.

### 3. What the hub does itself

In one transaction: the mark, every live VM row of the device `deleted`, every open device request `failed`, the DFX
key of the device revoked, the audit row `device.retire`.
After the commit: the content-free hint `decertified` to the
device (it ends a socket that raced in), and the signal `device.retired`, which runs the device-failure sweep at once
and the scheduler for the waiting sessions of the device's workgroups.

The sweep (ADR-087) counts a retired device as failed **at once** and, unlike for a device that may return, ends the
task's sessions on it also when no other device can take the task: the task does not wait for a device that never
comes back.
A task that can move, moves as after any device failure (successor, repeated instruction).
Every session
ends `stopped` with the existing reason `device_failed`, every open operation `failed` with `device_failed`, each with
its usual audit rows.

The hub refuses the device from the commit on (`401 key_revoked` on every signed request, also the WebSocket): no
code change, `removed` is already a refused state.

### 4. What only the key holders can do, and what the hub does instead

The device decides nothing (E-62, E-76, E-78) and the hub signs nothing in an organization's or the platform's name.
So the retirement is complete at the hub, and the log entries that the cryptography demands stay with whoever holds
the key.
The answer of the call names them (`owed`), and the clients show them to the right person:

- **A retired platform device:** the platform root appends `device_decertify` (`agent-hub platform decertify`) and
  renews the platform key (`agent-hub platform key`).
  Everything after that exists today: the orgs owe the rotation,
  the admins' browsers unassign and rotate by themselves, every `CK` the device sealed is dropped.
  Until then the
  device is refused and hidden; key recipients are still computed from the logs.
- **A retired org device:** an admin of its organization removes it (`remove` + R + the `CK` rotation) with the
  existing "Unpair" or `agent-platform member remove`.
  The hub stores no pending entry it could not have signed; the
  owed removal is derived: an org device with a retirement mark that is still an active member of its organization.
  The org's admins see it as a notice on the device page of the organization with the one action that removes it; no
  client removes it on the hub's word alone (the rotation job's rule above).

Until the key holder acts, the device cannot fetch any key, wrap, event or credential (the hub refuses it), and new
epochs that clients still wrap for it lie at the hub out of its reach.
The keys the device took before stay on its disk
(04-crypto.md §5.10: "Already read content stays with the removed principal"); the rotation the key holder sends is
what makes later content unreadable for those keys.
That is the honest limit of a retirement the platform performs alone.

### 5. Lists

A retired device is in no list.
The hub leaves it out wherever it lists devices (most readers already do); the
organization's list, which the clients build from the log, gets the mark from the hub's rows and leaves the device
out; the org's admins see the owed removal instead (§4).

### 6. Feature switch

The route, the web action and the CLI command belong to the feature `device_retirement` (`src/agent_hub/features.json`).
What only acts on stored retirements (the refusal, the list filter, the sweep rule, the projection
guards, the field `retired`) is not switched: with the feature off no new retirement can be made, and a stored one keeps
its effect.

## Contract

This section is the contract for the three implementations (hub, CLI, web).
Where it names an existing element, that
element is reused as it is.

### C1. Feature switch

- `src/agent_hub/features.py`: `DEVICE_RETIREMENT = "device_retirement"`, added to `FEATURES`.
  No entry in
  `KIND_FEATURES` (no sealed event kind).
- `src/agent_hub/features.json`: the switch `device_retirement`, one line per environment.
- `GET /v1/config` publishes it: `features: {"work_management": bool, "device_retirement": bool}`.
  The hub always
  sends `device_retirement`; in `contracts/api/config.response.json` it is optional, because a hub older than the
  feature does not send it, and a client reads its absence as off.
- The route of C2 declares `feature="device_retirement"`; while it is off the path is answered like any unknown one
  (`404 not_found`).
- Web: `featureOn(config, "device_retirement")` (`web/src/core/work/features.ts`).
  CLI: reads `features` of
  `GET /v1/config` before it sends anything (C9).

### C2. `POST /v1/platform/devices/{device}/retire`

Auth `browser`, right `platform:operator` (03-api.md §1, the right of the pause), `feature="device_retirement"`.

Request (closed object, strict types, `extra="forbid"`):

```json
{"reason": "Mac mini in office 2 is broken for good", "confirm": "01a2104e-0000-7000-8000-000000000000"}
```

- `reason`: one line of 1-200 characters without control characters and not only spaces (U+0020): the rule and
  pattern of the pause reason (`agent_hub.platform.routes.REASON_PATTERN`, `pause.REASON_MAX`,
  `common.json#/$defs/placement_pause_reason`).
- `confirm`: the device ID of the path again, in the same lower-case form (`common.json#/$defs/uuid`; an upper-case
  ID is out of form, pointer `/confirm`).

Checks, in this order (the first that fails answers):

1. Body out of form: `400 request_invalid` with the pointers (`/reason`, `/confirm`), as every closed body; an
   unknown field has the pointer `""` (the body itself), as for every closed body of the hub.
   The body is checked
   before the role: a malformed body is `400` also for a user without the role.
2. The path's device ID: as the pause (`agent_hub.workgroups.routes.path_id`).
3. Not a platform operator (`agent_hub.platform.fleet.is_admin` with `OPERATOR_ROLES`): `403 forbidden`.
4. `confirm` differs from the path's device ID: `400 request_invalid`, pointer `/confirm` (after the role: a user
   without the role gets `403` also for a `confirm` that differs).
5. The device row `FOR UPDATE`, without the global audit lock (`AUDIT_LOCK`): the lock order is the device row first,
   then the rows the effects change (VM rows, open device requests, DFX keys), and the audit lock last, taken by
   `append_audit` for the audit row - the order of every writer that changes these rows and then audits (the connect,
   disconnect and expiry of a presence, `agent_hub.stream.presence`; the pause; a device request's change,
   `agent_hub.requests.store`; the VM and DFX items of the outbox).
   An audit lock taken first would wait for the row
   that such a writer holds while it waits for the audit lock (`deadlock detected`).
   The writers that take the audit
   lock first never wait for these rows: `failover.sweep.handle` takes device rows `SKIP LOCKED`, and the scheduler
   places nothing on an offline or removed device.
   No row: `404 not_found`.
   A row with `state = 'removed'` and no `retired_at` (none exists; no code writes one):
   `404 not_found`, as the pause.
6. Already retired: `200` with `changed: false` and the stored values (the first operator, time and reason stay); no
   write, no audit row (`audit.recorder.unchanged`, ADR-063 §1).
   This check comes before the online check, so a repeat
   always answers `200`.
7. Online (a `device_presence` row with `disconnected_at IS NULL` and `last_heartbeat_at` inside the online window,
   `agent_hub.scheduler.load.online_after` with `AGENT_HUB_DEVICE_ONLINE_SECONDS`, the rule of the overview's
   `online`): `409 conflict`, the body exactly `{"error": "conflict", "detail": {"reason": "device_online"}}`.

Effects (same transaction, in this order):

1. `UPDATE hub.device SET state = 'removed', retired_at = <hub clock>, retired_by = <operator>, retire_reason =
   <reason>, updated_at = GREATEST(updated_at, <hub clock>) WHERE id = <device>`.
   The pause columns stay as they are.
2. `UPDATE hub.vm SET state = 'deleted', state_at = <hub clock> WHERE device_id = <device> AND state <> 'deleted'`;
   the number of rows is `vms`.
3. The device's open requests (`pending`, `delivered`) locked `FOR UPDATE` and set `failed`
   (`agent_hub.requests.store.fail_device`, without their audit rows yet); their number is `requests`.
4. The revocation statement of the DFX keys as it is (`agent_hub.models.dfx._REVOKE`, run through
   `models.dfx.revoke`, which `models.dfx.plan` also uses as its first step); `dfx_keys` is the number of returned
   rows that name this device.
5. The audit rows, last (the lock order of check 5): `device.retire` (C8), then one `device_request.failed` per failed
   request (`requests.store.audit_state`; actor the hub, detail `{kind, error_code: "device_not_assigned"}`, the form
   the job `requests.expire` writes for a device that is no longer eligible, `requests.store.fail_ineligible`): every
   transition of a request is audited.
   A failed request sends nothing else, as there; its user reads the state.

After the commit (a failure here is logged and never turns the stored retirement into an error):

1. `publish(Audience(kind="device", id=<device>), "decertified", {})`: the existing content-free hint; a socket of the
   device that connected after the check ends with the policy close code.
2. `signals.emit("device.retired", device_id=<device>)`.
   Its handler (`agent_hub.scheduler.signals.on_retired`) runs
   one pass of `failover.sweep.sweep` at once on the scheduler's thread for audited work and then queues the scheduler's
   re-run for the waiting sessions of the device's workgroups (what the signal `device.pause` does after an opening) on
   its placement thread, so in this order ([ADR-2964](2964-a-placement-never-waits-for-the-audit-lock.md)).
   The 15 s job `failover.sweep` is the fallback.

3. The hint `reconcile` to every device whose DFX key the transaction revoked and, when one was revoked, to the
   elected issuer (`models.dfx.issuer`), once each: what the job `models.dfx_keys` sends after its pass
   (`agent_hub.models.jobs.keys_pass`), so the issuer deletes the provider key at once and no key revoked in the same
   statement is revoked silently.
   The revocation stays in the transaction rather than being left to the job: the key
   must not serve for one more job interval, and `dfx_keys` counts what this transaction revoked.

All three happen only after a retirement that changed the device (`changed: true`), not after a repeat.

Response `200` (the same form for `changed: true` and `false`):

```json
{
  "device_id": "01a2104e-0000-7000-8000-000000000000",
  "changed": true,
  "retired": {"at": "2026-12-12T10:15:30.123Z", "by": "01a2091c-0000-7000-8000-000000000000", "reason": "Mac mini in office 2 is broken for good"},
  "kind": "org",
  "owner_org": "01a20d8c-0000-7000-8000-000000000000",
  "owed": {"platform_decertify": false, "org_removal": ["01a20d8c-0000-7000-8000-000000000000"]}
}
```

- `retired`: `common.json#/$defs/device_retirement` (new): `{at, by, reason}`, header time format, `by` the
  operator's user ID.
- `kind`, `owner_org`: of the device row (`owner_org` null for a platform device).
- `owed.platform_decertify`: true for a platform device while the hub's verified platform-log state still holds a valid
  certification of it (a `device_certify` without a later `device_decertify`; the state `agent_hub.platform.log.state`
  verifies), else false (always false for an org device).
- `owed.org_removal`: for an org device `[owner_org]` while it is still an active member there (`hub.org_member`,
  `removed_seq IS NULL`), else `[]`; always `[]` for a platform device (its decertification makes every org's admins
  unassign it by themselves).
  Computed at every answer, so a repeat shows what is still owed.
  The contract caps it at
  one entry (`maxItems: 1`); an org device whose row names no `owner_org` answers `owner_org: null` and
  `org_removal: []`.

Errors: `400 request_invalid`, `403 forbidden`, `404 not_found`, `409 conflict` (`device_online`).
No new error code.

Idempotency: the call is idempotent by its effect (step 6 above); it carries no `Idempotency-Key` of its own.

### C3. Data model and migration (hub series, IDs)

Created with `python scripts/new_migration.py hub device_retirement --purpose "the retirement of a device: who, when
and why; final"`; the stem is `20261212091414_device_retirement`, referred to by that full stem everywhere.
The
migration files of the hub are formatted with `{writer}`, so braces in its SQL are doubled (since #1236 a single brace
that is no placeholder also stays as written; `{{` and `}}` still become one brace).

```sql
ALTER TABLE hub.device
  ADD COLUMN retired_at    timestamptz NULL,
  ADD COLUMN retired_by    uuid        NULL,
  ADD COLUMN retire_reason text        NULL CHECK (retire_reason IS NULL OR char_length(retire_reason) BETWEEN 1 AND 200),
  ADD CONSTRAINT device_retired CHECK (
    (retired_at IS NULL AND retired_by IS NULL AND retire_reason IS NULL)
    OR (retired_at IS NOT NULL AND retired_by IS NOT NULL AND retire_reason IS NOT NULL AND state = 'removed')
  );

CREATE FUNCTION hub.device_retired_final() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF OLD.retired_at IS NOT NULL AND (
       NEW.retired_at IS DISTINCT FROM OLD.retired_at
    OR NEW.retired_by IS DISTINCT FROM OLD.retired_by
    OR NEW.retire_reason IS DISTINCT FROM OLD.retire_reason
    OR NEW.state <> 'removed') THEN
    RAISE EXCEPTION 'a retired device stays retired' USING ERRCODE = 'check_violation';
  END IF;
  RETURN NEW;
END $$;
REVOKE ALL ON FUNCTION hub.device_retired_final() FROM PUBLIC;
CREATE TRIGGER device_retired_final BEFORE UPDATE ON hub.device
  FOR EACH ROW EXECUTE FUNCTION hub.device_retired_final();
ALTER TABLE hub.device ENABLE ALWAYS TRIGGER device_retired_final;
```

The `REVOKE` follows the rule of every trigger function of the hub schema (`tests/platform/hub/test_schema.py`,
`test_public_has_no_rights`: PUBLIC holds no right on a function of `hub`).

Additive: the previous hub code starts on this schema (it never writes the new columns and never sets `removed`).
No row is backfilled. 02-data-model.md §2.1 names the columns.

Projection guards (`agent_hub.platform.projection`), so that an appended entry and `agent-hub rebuild-projections`
leave a retired device as it is:

- `_certify`: the `ON CONFLICT (id) DO UPDATE ... WHERE hub.device.kind = 'platform' AND hub.device.retired_at IS
  NULL`;
- `_decertify`: `... WHERE id = %s AND kind = 'platform' AND retired_at IS NULL`.

`mark_rotation_pending` after a `device_decertify` of a retired device runs as for any other (its effect is wanted).

### C4. Sessions: the device-failure sweep (`agent_hub.failover.sweep`)

- `failed_devices`: a device with `retired_at IS NOT NULL` is failed at once, whatever `offline_since` and the
  failover seconds say: `WHERE d.retired_at IS NOT NULL OR (<today's condition>)`; `Failed.offline_since` is
  `COALESCE(d.offline_since, d.retired_at)` (it is the detail of `session.interrupted`).
  `Failed` gets
  `retired: bool`.
- `handle`: when the newest main session lies on a failed device that is retired and `target` finds no device, the
  task's sessions there end as in the branch "closed task, or main session elsewhere" (each `stopped` with
  `device_failed`, `prompts.carry_over(..., create=False)`, `end_operations`), instead of waiting.
  With a target the
  task moves as today.
  `resume` never applies (a retired device cannot connect).
- Every ended session gets the hint `reconcile` as today (dropped: the device is offline) and its usual audit rows
  (`session.interrupted`, the `stopped` transition, `operation` steps `failed` with `device_failed`).
- No new reason: `device_failed` is used (no change of `contracts/enums`, of the web's catalogs or of the runner).

### C5. Authentication and enrollment

- No code change: `resolve_device` answers `401 key_revoked` for `state = 'removed'` (`REVOKED_STATES`); every signed
  device request and `GET /v1/device/ws` are refused from the commit on.
- A new enrollment with the retired device ID is `409 id_conflict` (as for every known ID).
  The machine comes back
  only as a new device: `agent-runner uninstall`, then a new enrollment with a new invitation (org device: an org
  admin's device invitation; platform device: `invite-device`, `enroll --platform`, `certify-pending`;
  runbooks/device-certification.md).

### C6. Lists

Hub (the list filter rule: a device with `state = 'removed'` is in no list of devices; the one exception below
carries the mark so that the clients can do the same):

- Reader: `GET /v1/platform/fleet` (`platform.fleet`: devices, VMs, summary)
  - Change: none: `state <> 'removed'` already
- Reader: `GET /v1/workgroups/{wg}` devices, `GET /v1/workgroups/{wg}/device-candidates` (`workgroups.read`)
  - Change: none: `state = 'active'` already
- Reader: `GET /v1/me/devices` (`credentials.eligibility`), scheduler, placement, central routing, platform-key recipients, DFX keys, webhooks, `GET /v1/platform/waiting`, scheduler health
  - Change: none: `active` required or `removed` excluded already
- Reader: `GET /v1/orgs/{org}/devices` (`workgroups.read.org_devices`)
  - Change: the row of a retired device stays while its org membership is active, with `state: "removed"` and the new field `retired: {at, by, reason}` (`$defs/device_retirement`); every other row carries `retired: null`; its `vms` is empty (every VM row is `deleted`)
- Reader: `GET /v1/monitoring/overview` (`monitoring.read`)
  - Change: leaves out the devices whose row has `retired` (no capacity of the org any more); their VMs are `deleted` already

Clients (the org device list is built from the verified log, 06-web.md §7.3):

- web `web/src/core/org/devices.ts` and CLI `src/agent_platform/devices.py`: a device of the log whose hub row
  carries `retired` (not null) is not in the device list, in no count and in no choice (composer, workgroup default,
  assignment).
  Key recipients are still computed from the verified log, unchanged.
- The org's admins get the owed removal (C9, C10).

### C7. Keys and cryptography (04-crypto.md §4.7, §4.15, §5.10)

No new format, label, log entry type or verifier rule.

- Key or grant: The device's signing key (`device.<hex>`)
  - Effect of the retirement: refused at once (`401 key_revoked`); it opens nothing and is re-issued only by a new enrollment (A25)
  - What is still owed, by whom: nothing
- Key or grant: Device WebSocket
  - Effect of the retirement: ended by the hint `decertified`
  - What is still owed, by whom: nothing
- Key or grant: DFX key of the device (`hub.dfx_key`)
  - Effect of the retirement: revoked in the transaction; the issuer deletes it after its next device state (`revoke`)
  - What is still owed, by whom: nothing
- Key or grant: Open device requests
  - Effect of the retirement: `failed`
  - What is still owed, by whom: nothing
- Key or grant: Sessions, their operations, orchestrator pairings, handed runs
  - Effect of the retirement: ended by the sweep (C4) with the existing revocations at the end of a session
  - What is still owed, by whom: nothing
- Key or grant: Central certificate
  - Effect of the retirement: no longer valid (it needs an `active` device)
  - What is still owed, by whom: nothing
- Key or grant: Workgroup and org keys of an **org device** (membership log)
  - Effect of the retirement: the hub serves it no wrap, event or key
  - What is still owed, by whom: an admin of the owning org: `remove {subject: device}` + one `rotate` per element of R + wraps, one batch; the users whose `CK` it was eligible for rotate `CK` (existing jobs)
- Key or grant: Platform key, `CK` seals and org keys of a **platform device**
  - Effect of the retirement: the hub serves it nothing; the hub replaces `CK` rows it sealed (it is no `active` platform device)
  - What is still owed, by whom: the platform root: `device_decertify` (`agent-hub platform decertify --key-file <key> --hub <url> --device <id>`), then `agent-hub platform key` (new epoch); then the orgs' admins' browsers unassign and rotate by themselves (job 4)

The keys the device took before its retirement stay on its disk; only the rotation of the key holder makes later
content unreadable for them (04-crypto.md §5.10).

### C8. Audit

- Action `device.retire` (group `device`, `contracts/enums/audit-actions.json`, `contracts/audit/device.retire.json`),
  actor kind `user` (the operator), result `ok`, `device_id` and target (`device`, the device ID), `org_id` = the
  owning org for an org device (so its admins see it in `GET /v1/orgs/{org}/audit`), null for a platform device.
- `detail` (closed): `{"kind": "platform"|"org", "state_before": "pending_certification"|"active"|"decertified",
  "vms": int, "requests": int, "dfx_keys": int}`.
  The reason stays on the device row (as for `device.pause`).
- A repeat (`changed: false`) writes no row.
  The sessions' own rows come from the sweep.

### C9. Web (06-web.md §7.3, §7.6)

- `/platform/fleet/:device` is the one place of the action.
  It stands apart from every harmless control, at the end
  of the page (C13 of §12.3c), and is shown only while `featureOn(config, "device_retirement")` and the verified
  platform log grants the signed-in user the role `operator` (a helper next to `isPlatformAdmin`,
  `web/src/core/platform/admin.ts`).
  For an online device it is disabled with the sentence that only an offline
  device can be retired.
- The confirmation dialog says in words what happens (gone from every list, its sessions end, it can never connect
  again under this identity, nothing is deleted) and what stays owed for this kind of device; it asks for the reason
  (one line, 1-200 characters, the hub's rule) and a confirmation box ("I understand that this cannot be undone");
  only both enable "Retire for good".
  The client sends `confirm` = the ID of the device the page shows.
- After `200` the page goes to `/platform/fleet` with a notice that names what is owed from `owed`: for a platform
  device that the platform root must still decertify it (the command in a copyable code block next to the sentence,
  §12.3c C11), for an org device that an admin of its organization must still remove it.
  Errors are catalog
  sentences (`403`, `404`, `409` `device_online`, `400`), the code a detail on request.
- `/o/:org/devices`: a retired device is not in the list (C6).
  For an admin of the organization, a notice above the
  list names each retired org device that is still a member - its name, "retired by the platform operator", the
  time (relative, exact on demand), the reason - with the one action "Remove from the organization", which is the
  existing "Unpair" (`unpairPlan` + rotation batch) with its confirmation.
  A retired platform device is only hidden
  (the root's decertification removes it from the org's log by itself).
  Members who are no admins see nothing new.
- Catalogs English and German in step; `docs/platform/agent-parity.md` names the new endpoint.

### C10. CLI (11-agent-access.md §8)

- New `agent-platform device retire --device <id> --reason <text>` (module `src/agent_platform/deviceretire.py`,
  registered like `devicepause.py`; the guide's device section).
  It checks the UUIDv7 and the reason rule before it
  asks the hub (`invalid_argument`, reasons `device`, `reason`), reads `features` of `GET /v1/config` and ends with
  `hub_refused`, reason `device_retirement_off`, before it sends anything when the feature is off; it sends
  `{reason, confirm: <device>}` and verifies the answer's form (`response_invalid` otherwise).
  It asks no question of
  its own (E-11).
  Result: the hub's answer plus `next`: for `owed.platform_decertify` the root's command, for each org
  of `owed.org_removal` `agent-platform member remove --org <org> --user <device>` for an admin of that org.
  A `409
  conflict` `device_online` is `hub_refused` with reason `device_online`.
- `agent-platform device list`: a retired device is left out of `devices`; for an admin it is listed under `retired`
  (`device_id`, `retired`) with `next` `agent-platform member remove --org <org> --user <device>`.

### C11. Runner

No change.
A retired device that comes back anyway is refused (`401 key_revoked`, signed by the hub); after the
confirmation window the runner stops every session, deletes every workgroup VM and every scope key and persists
`device_revoked` (05-runner.md §3.5).
An own device uninstalls itself only on a verified `remove` in every org
(`device_removed`), which the org admin's removal of §4 gives.

### C12. Contracts and rollout

- `contracts/api/platform-device-retire.{request,response}.json`, its row in `contracts/api/INDEX.json` (auth
  `browser`, right `platform:operator`), `contracts/common.json#/$defs/device_retirement`, the optional `retired` of
  `contracts/api/org-devices.response.json`, the audit contract and enum of C8, fixtures, and
  `contracts/changes/DEVICE-RETIRE.md`.
- Rollout: the migration, then the hub (behind its switch), then the CLI and the web.
  An older hub answers
  the route `404`; an older client shows a retired org device as a log member with state `removed` and no presence.

## The second case: a device of an organization the operator is no member of

The device `01a2104e-...` (kind `org`, owner org `01a20d8c-...`): a platform operator **can** retire it.
Nothing in
the right `platform:operator` depends on membership, as for the pause, and the retirement reads no content of the
organization.
The hub refuses the device at once, ends its sessions, hides it from the platform overview and, through
the mark, from the organization's own lists.

What blocks the rest is the membership log: only an **admin of org `01a20d8c-...`** can sign its `remove` and the
rotation R it owes.
The platform does not hold that key and does not pretend to: the answer names
`owed.org_removal: ["01a20d8c-..."]`, the org's admins see the notice with "Remove from the organization", and the
audit row is in that org's audit.
Until an admin acts, the device stays a member of the org's verified log, so
clients still wrap new epochs for it; those wraps stay at the hub, which refuses the device.
If the org has no admin
who acts, that state stays - safe for the platform, and for the organization only as far as the device's disk is
safe.

## Rejected alternatives

- **Deleting the rows.**
  An operator retires the device and orders no deletion of its data, so deleting the rows would be a deletion of the software's own accord (E-66).
- **A new state `retired`.**
  It would need a change in every reader that today requires `active` or excludes
  `removed` (more than thirty queries) and in the state contract, for the same meaning.
  `removed` exists, has no writer
  and is read as gone everywhere; the three columns carry who, when and why.
- **The pause plus an unassignment.**
  The pause keeps the device's key valid and the device listed; the unassignment
  needs an org admin's signature.
- **The hub signs the `remove` or the `device_decertify`.**
  The hub holds no key of a principal and must not: it would
  make the hub an author of the logs it verifies.
- **Admins' browsers remove a retired device by themselves.**
  A hub that could make clients remove devices could
  remove any device; the rotation job acts only on verified facts.
- **Decertification alone.**
  It exists for platform devices only, needs the root key and leaves the device in the
  org lists until the browsers unassign it; retirement complements it and covers org devices.
- **Waiting for the failover delay.**
  A device that never returns would hold every task without another device for
  ever.

## Reused and added (REVIEW.md "Use what already exists")

Line numbers are those of the branch head of this pull request (checked by a script against every named line).

Reused:

- The right of the pause: `OPERATOR_ROLES` (`src/agent_hub/platform/pause.py:40`) checked with `is_admin`
  (`src/agent_hub/platform/fleet.py:84`); the route pattern of `put_device_pause`
  (`src/agent_hub/platform/routes.py:265`) and the path ID `path_id` (`src/agent_hub/workgroups/routes.py:26`).
- The lower-case UUIDv7 of `common.json#/$defs/uuid`: `Uuid7` (`src/agent_hub/auth/fields.py:19`), the field type of
  `confirm` (`src/agent_hub/platform/routes.py:109`).
- The reason rule of the pause: `REASON_PATTERN` (`src/agent_hub/platform/routes.py:65`), `REASON_MAX`
  (`src/agent_hub/platform/pause.py:41`), `common.json#/$defs/placement_pause_reason`; in the CLI the pause's rule,
  now the function `reason_ok` (`src/agent_platform/devicepause.py:29`), which the pause and the retirement share.
- The repeat without an audit row: `unchanged` (`src/agent_hub/audit/recorder.py:51`); the online rule of the overview:
  `online_after` (`src/agent_hub/scheduler/load.py:145`).
- The lock order of the writers of a device row: the connect (`src/agent_hub/stream/presence.py:134`), the pause
  (`src/agent_hub/platform/pause.py:59`) and a device request's change (`src/agent_hub/requests/store.py:209`) lock
  their rows first and the audit lock last; the retirement does the same (C2 step 5).
- The audit of a request transition: the form of `fail_ineligible` (`src/agent_hub/requests/store.py:288`, actor the
  hub, error code `device_not_assigned` at `:300`) for the requests a retirement fails.
- The state `removed` and its refusal: `REVOKED_STATES` (`src/agent_hub/device/keys.py:34`), used by
  `resolve_device` (`src/agent_hub/device/keys.py:42`) for `401 key_revoked`.
- The device-failure sweep: `failed_devices` (`src/agent_hub/failover/sweep.py:94`), `end` (`:169`),
  `end_operations` (`:187`), `target` (`:227`), `move` (`:243`), `handle` (`:279`), and `carry_over`
  (`src/agent_hub/sessions/prompts.py:559`).
- The DFX revocation: `_REVOKE` (`src/agent_hub/models/dfx.py:67`), now run through `revoke` (`:98`), which `plan`
  uses as well; the issuer `issuer` (`:77`) and the hints of `keys_pass` (`src/agent_hub/models/jobs.py:28`).
- The hint `decertified` (`src/agent_hub/platform/routes.py:142`, the decertification of the platform log) that ends a
  socket (`src/agent_hub/stream/ws.py:183`).
- The scheduler re-run of the signal `device.pause`: `on_device` (`src/agent_hub/scheduler/signals.py:61`).
- The org's removal: "Unpair" `unpairPlan` (`web/src/core/org/devices.ts:546`) and `agent-platform member remove`
  `member_remove` (`src/agent_platform/membership.py:307`); the platform's: `agent-hub platform decertify` and `key`
  (`src/agent_hub/platform/cli.py:749`, `:746`).
- The web's operator role: `OPERATOR_ROLE` (`web/src/core/platform/admin.ts:11`, its one definition, moved there from
  `web/src/core/subscriptions/subscriptions.ts`, which re-exports it at `:46`; also re-exported at
  `web/src/core/platform/fleet.ts:35`).
- The web's confirmation dialog: `ActionDialog` (`web/src/ui/screens/members/ActionDialog.tsx:59`) with its classes
  `BUTTON`, `PRIMARY` and `DANGER` (`:11`, `:12`, `:13`); it gained the optional prop `errorText` (`:56`) for the
  sentences of a caller's own refusals.
- The web's shared components and helpers: `featureOn` (`web/src/core/work/features.ts:19`, used at
  `web/src/ui/screens/platform-fleet/PlatformFleetScreen.tsx:1252`), `CopyButton` (`web/src/ui/calm/CopyButton.tsx:53`,
  used at `web/src/ui/screens/platform-fleet/PlatformFleetScreen.tsx:602`), `Disclosure`
  (`web/src/ui/calm/Disclosure.tsx:94`, used at `web/src/ui/screens/platform-fleet/PlatformFleetScreen.tsx:596`,
  `:1144`), `TimeLabel` (`web/src/ui/calm/TimeLabel.tsx:37`, used at `web/src/ui/screens/devices/DevicesScreen.tsx:262`)
  and `useUnits` (`web/src/ui/screens/monitoring/units.ts:56`, used at
  `web/src/ui/screens/devices/DevicesScreen.tsx:238`).

Added, each because nothing does its job:

- The route `POST /v1/platform/devices/{device}/retire`: `post_device_retire` (`src/agent_hub/platform/routes.py:283`)
  with `RetireRequest` (`:104`) and the `reconcile` hints of the revoked DFX keys (`:301`);
  in `src/agent_hub/platform/retire.py`: `RETIRE`, `ONLINE` and `NOT_ELIGIBLE` (`:66`, `:67`, `:68`), `Retired`
  (`:74`), `owed` (`:82`), `_answer` (`:96`), `retire` (`:108`; the device row locked at `:125`, the requests failed at
  `:149`, the audit row at `:154` and the rows of the failed requests at `:176`) and `_key_hints` (`:183`) - no
  element retires a device; the pause only closes it for new sessions.
  The feature `DEVICE_RETIREMENT`
  (`src/agent_hub/features.py:51`, `src/agent_hub/features.json:12`).
- The failure of a device's requests in two steps, so that the audit lock comes last: `fail_device`
  (`src/agent_hub/requests/store.py:216`, locks and fails the open requests) and `audit_state` (`:236`, the audit row
  of one transition, which `_set_state` at `:209` now calls as well) - `_set_state` writes the row and its audit row
  at once, which would take the audit lock before the DFX revocation.
- The three columns (`src/agent_hub/db/migrations/20261212091414_device_retirement.sql:14`) and the trigger
  `device_retired_final` (`:22`, `:34`) - nothing records who retired a device and keeps it retired; the projection
  guards (`src/agent_hub/platform/projection.py:69`, `:97`).
- The audit row `device.retire`: `src/agent_hub/audit/actions.py:244`, `src/agent_hub/audit/detail_schemas.py:429`,
  `contracts/audit/device.retire.json:7`, `contracts/enums/audit-actions.json:341`.
- The contracts: `contracts/api/INDEX.json:3718` (`platform-device-retire.{request,response}.json`),
  `features.device_retirement` of `contracts/api/config.response.json:162`, `$defs/device_retirement`
  (`contracts/common.json:528`) and `retired` of `contracts/api/org-devices.response.json:131`.
- The field `retired` of the org device list: `retirement_json` (`src/agent_hub/workgroups/read.py:266`, set at
  `:260`) - the clients build that list from the log and need the mark; the monitoring filter
  (`src/agent_hub/monitoring/read.py:371`).
- The signal `device.retired`: `on_retired` and `retired` (`src/agent_hub/scheduler/signals.py:79`, `:66`), registered
  at `:103`; the sweep's rule for a retired device (`src/agent_hub/failover/sweep.py:94`, `Failed.retired` `:79`,
  `end_all` `:177`, the branch at `:312`) - no signal starts the sweep for one device, and the sweep waited for every
  device.
- The CLI command `agent-platform device retire` (`src/agent_platform/deviceretire.py`): `retire` (`:124`), `_retire`
  (`:154`) and `register` (`:158`); the helpers `enabled` (`:38`, the feature of `GET /v1/config`), `remove_command`
  (`:46`), `decertify_command` (`:52`), `retirement` (`:57`), `org_rows` (`:74`), `retired_devices` (`:82`),
  `_retirement` (`:88`) and `_valid` (`:100`, the form of the answer); its registration
  (`src/agent_platform/registry.py:100`); the error texts `device_retirement_off` and `device_online`
  (`src/agent_platform/errors.py:430`, `:435`).
- The CLI's lists leave a retired device out: `agent-platform device list` through `_hub_rows` and `device_rows`
  (`src/agent_platform/devices.py:127`, `:139`); `agent-platform org show` (`org_show`, `src/agent_platform/orgs.py:148`,
  the filters at `:154`, `:166`, `:168`, `:179` and `:204-205`: in no member list, device list or count although the
  log still names it); the device rule of a new task (`ensure_device`, `src/agent_platform/tasks.py:212`, the rule at
  `:221`: a retired device counts as none).
- The web's mark of a retired device: `DeviceRetirement` and `isDeviceRetirement` (`web/src/core/org/retirement.ts:7`,
  `:17`).
- The web's operator check: `isPlatformOperator` (`web/src/core/platform/admin.ts:20`, now also used by
  `operatorOrgs`, `web/src/core/subscriptions/subscriptions.ts:487`, and by
  `web/src/ui/subscriptions/UseEditor.tsx:93`) and `usePlatformOperator`
  (`web/src/ui/screens/platform-fleet/usePlatformAdmin.ts:16`).
- The web's call and its rules (`web/src/core/platform/fleet.ts`): `DEVICE_RETIREMENT` (`:312`), `RETIRE_REASON_MAX`
  (`:315`), `REASON` (`:320`) and `retireReasonValid` (`:323`), `RetireOwed` (`:329`), `Retired` (`:337`), `owedOf`
  (`:346`), `readRetired` (`:353`), `retireDevice` (`:373`) and `decertifyCommand` (`:396`).
- The web action of the operator (`web/src/ui/screens/platform-fleet/PlatformFleetScreen.tsx`): `RetireSection`
  (`:1215`, shown at `:1293`) behind `useRetireAllowed` (`:1250`), `RetireDialog` (`:1155`, on `ActionDialog` at
  `:1167`, opened at `:1244`) with the sentence of an invalid reason (`:1196-1197`), `RetireError` (`:1139`) with
  `RETIRE_ERRORS` (`:1136`), `RetiredNotice` (`:576`, with its Copy control at `:602` and its Close control at `:620`;
  shown at `:665`), `RetiredNoticeState` (`:561`), `retiredNoticeOf` (`:567`) and `useRetiredNotice` (`:634`, takes
  the answer handed to the overview once and clears the history entry).
- The sentences of the overview: `platform-fleet.retire.*` and `platform-fleet.retired.*`
  (`web/src/core/i18n/lazy/platform-fleet.en.json:94-119`, `web/src/core/i18n/lazy/platform-fleet.de.json:94-119`),
  among them `platform-fleet.retire.reason.invalid` (`web/src/core/i18n/lazy/platform-fleet.en.json:103`,
  `web/src/core/i18n/lazy/platform-fleet.de.json:103`) and `platform-fleet.retire.error.*`
  (`web/src/core/i18n/lazy/platform-fleet.en.json:106-110`, `web/src/core/i18n/lazy/platform-fleet.de.json:106-110`).
- The org list of the web leaves a retired device out: `retiredDeviceIds` (`web/src/core/org/devices.ts:207`) with
  `RETIRED_MAX_PAGES` (`:200`), `retirementOf` (`:286`), `RetiredDevice` (`:303`), `retiredOrgDevices` (`:313`) and
  `memberRows` (`:326`); `useRetiredDevices` (`web/src/ui/screens/devices/retired.ts:12`); the counts and choices of
  the workgroups (`workgroupRows` and `assignableDevices`, `web/src/core/org/workgroups.ts:55`, `:80`, the filters at
  `:68`, `:89`; `CreateDialog` and the hook, `web/src/ui/screens/workgroups/WorkgroupsScreen.tsx:127`, `:661`).
- The admins' notice of the owed removal: `RetiredNotices` (`web/src/ui/screens/devices/DevicesScreen.tsx:233`, shown
  at `:357`) with "Remove from the organization" (`:270`, the existing "Unpair") and `RETIRED_SHOWN` (`:228`); its
  sentences `devices.retired.*` (`web/src/core/i18n/lazy/devices.en.json:100-105`,
  `web/src/core/i18n/lazy/devices.de.json:100-105`).

## Consequences

- An operator retires a dead device in one call; it is gone from every list, refused and audited.
- What only a key holder can do stays visible as owed, to the person who can do it.
- The org device list now hides a device by a hub mark.
  This is display only: key recipients still come from the
  verified log.
