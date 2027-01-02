# Runbook: device enrollment, certification and decertification

Scope: execution devices (runner devices) of two kinds ([00 §9](../spec/00-overview.md#9-glossary)):
**platform devices** provided by DFX and certified in the platform log
([04 §5.9](../spec/04-crypto.md#59-platform-device-certification-and-assignment), ADR-023, ADR-026), and
**org devices** owned by an organization and enrolled with an org device invitation
([04 §5.8](../spec/04-crypto.md#58-org-device-enrollment), [05 §2.1](../spec/05-runner.md#21-enrollment)).
Prerequisite on the device: the runner is installed ([runner-installation.md](runner-installation.md)) with
`AGENT_RUNNER_HUB_URL` and `AGENT_RUNNER_PLATFORM_ROOT_KEY` configured.

## 1. Platform device

1. **Operator** (root key, [platform-root-key.md](platform-root-key.md)):
   `agent-hub platform invite-device --key-file <key> --hub https://<hub> [--expires-hours 24]` → prints the code.
   Hand it to the person installing the device through a confidential channel.
2. **Runner device**, as the runner account: `agent-runner enroll --platform --hub https://<hub> --code <code>`.
   Output `runner.enroll state=pending_certification kind=platform device_id=<id>`; the code is never printed.
   The
   device generates its identity (`device.json`, `keys/device.key` 0600 under `AGENT_RUNNER_HOME`), pins the hub key
   from `/v1/config` and verifies the platform log against its configured root key.
3. Start the daemon (`agent-runner service install --profile platform`, or `agent-runner run` in the foreground).
   Until
   certified it only polls `GET /v1/device/state` every 30 s.
4. **Operator:** `agent-hub platform certify-pending --key-file <key> --hub https://<hub>` certifies every pending
   enrollment whose invitation signature verifies; `--device <id>` (repeatable) limits it to named devices.
   Compare the
   `device_id` with the one the installer reported in step 2 before certifying.
5. **Check:** on the device `agent-runner doctor` reports
   `hub ok active`.
   Private organizations get the device assigned automatically when it is the best candidate; other
   organizations need platform access (`grant-org-access --org <id>`, ADR-026) and an admin who assigns it to a
   workgroup in the web UI (Devices).

## 2. Org device

1. **Org admin**, in the web UI: Devices → invite a device → copy the one-time code (the browser builds the
   invitation package; the hub sees only the derived `invite_id`).
2. **Runner device:** `agent-runner enroll --hub https://<hub> --code <code>` (without `--platform`).
   The device opens the
   package, verifies the membership log, pins the hub key from the package and appends its `accept`.
   A failure leaves
   no partial identity.
3. Start the daemon with `agent-runner service install --profile org` (mailbox login automation off).
4. **Org admin:** assign the device to workgroups (Devices); the browser wraps the workgroup and org keys for it.

## 3. Decertification and removal

- Case: Platform device retired or suspected compromised
  - Action: `agent-hub platform decertify --key-file <key> --hub https://<hub> --device <id>`
  - Effect: appends `device_decertify`; the hub refuses the device at once; the runner, once the refusal is confirmed for 60 s, stops all sessions, deletes its workgroup VMs and all scope keys and records `device_revoked` (doctor `sync device_revoked`)
- Case: Org device removed by an org
  - Action: org admin unassigns or removes the device (Devices); browsers then send the rotation batch automatically ([06 §11](../spec/06-web.md#11-background-jobs-corejobs) job 4)
  - Effect: the device loses its workgroups; it deletes the VMs and the scope keys of that org
- Case: Device (platform or org) taken out for good, online or offline, without a step on the device
  - Action: a platform operator, or for an org device also an admin of the organization that owns it ([ADR-5845](../adr/5845-a-device-is-retired-online-or-offline.md)): `agent-platform device retire --device <id> --reason "<why>"`, or "Retire device" on the device's page of the platform overview ([ADR-1006](../adr/1006-retiring-a-device-that-will-not-return.md); feature `device_retirement`)
  - Effect: the hub refuses the device at once, ends its connection and its sessions (each task moves to another device or ends with `device_failed`), marks its VMs deleted and lists it nowhere; still owed: for a platform device the root's `decertify` (above) and `agent-hub platform key`, for an org device the removal by an admin of its organization (Devices, "Remove from the organization")
- Case: Device taken out of service
  - Action: after decertification/removal, on the device: `agent-runner uninstall`
  - Effect: removes the service, every VM the runner created, the store and (without `--keep-identity`) the identity

After a decertification every organization that had the device assigned must rotate the keys the device held
(`rotation_pending`); admins' browsers do it at the next sign-in.
Content the device already read stays known to it
(04 §9).
Do not re-certify a decertified identity: uninstall and enroll the device anew with a new invitation.

Closing a device only for new sessions, without decertifying it or touching keys: section 5.

## 4. Faults

| Symptom | Cause | Remedy |
|---|---|---|
| `enroll` refused `invite_code_invalid` / `invite_expired` | wrong or expired code | new invitation |
| `certify-pending` certifies nothing | enrollment not received, or invitation signature invalid | check `agent-runner status` on the device; re-enroll with a new code |
| doctor `hub fail platform_root_mismatch` | the device's `AGENT_RUNNER_PLATFORM_ROOT_KEY` differs from the hub's | fix the configuration (never the hub's key) |
| doctor `sync fail platform_stopped` | the platform log failed verification (rollback or fork) | treat as hub incident; after the cause is understood `agent-runner doctor --clear platform_stopped`, restart the daemon |
| doctor `sync fail device_revoked` | device decertified or key revoked | uninstall; not clearable |

## 5. Closing a device for new sessions

For maintenance, a suspected fault or a device that should run out: the device keeps its certification, its
assignments and its keys and takes no new session (ADR-075 addendum 11).
A **platform operator** (a user with
the platform role `operator`, granted with `agent-hub platform grant-role operator --user <id>`; `inviter` is not
enough) runs, from a computer paired with `agent-platform`:

```sh
agent-platform platform fleet                                        # find the device; its `pause` is null while open
agent-platform device pause --device <device_id> --reason "<why, one line of 1-200 characters, not only spaces>"
agent-platform platform fleet                                        # `pause`: since when, by whom, why
```

Both commands are idempotent (`changed: false` when nothing changed; a device closed already keeps its first time,
operator and reason - to change the reason, resume and pause again).
Each change writes an audit row (`device.pause`,
`device.resume {since}`, actor: the operator).

A production rollout closes devices by itself, for its release request ([platform-release.md §1.3](platform-release.md#13-closing-the-devices-and-proving-their-release)): the overview then shows `by` null and `release`.
Closing such a device yourself takes it over, and the rollout does not open it any more.

**What changes.**
The scheduler reads the switch on every placement (every hub, also after a restart) and counts the
device exactly as an offline device: no new task, no follow-up after a stop, no next attempt after a refusal, no
waiting session re-placed onto it, no move of a failed device's tasks onto it.
A task whose chosen device is the closed device goes to
another device (a chosen device is a preference, changed by rule E-78 point 6, pull request #960); a workgroup default is
never applied; choosing the closed device anew is refused (`placement_invalid`).
When every device of a workgroup is closed, its new tasks wait with `device_offline`, as when
every device is offline.

**What does not change.**
Sessions that run there go on, take prompts and resume on their own VM; a closed parent device counts as offline and
so has no room for a new subagent: it goes to another device with room, and with none it still starts on its parent's
device (ADR-631 §7, always since ADR-1284); work VMs and browsers of running sessions stay.
While the hub switch `child_anywhere` is on (`src/agent_hub/features.json`), a new subagent with no device with room waits without a device until one has room, or its request is denied `workvm_unavailable` where no other device could ever start it, never on its parent's closed device (rule E-92).
While the feature switch `placed_test_runs` is on, the hub places a test run's VM by itself (ADR-1776), and a closed device is no target of a new one; a placed run that already runs there runs to its end.
The switch's environments are in `src/agent_hub/features.json`; while it is off a test run stays on its session's device, a closed device included.
The fallback to the parent's device while `child_anywhere` is off, the work VMs and browsers that stay on the session's device and the test runs while `placed_test_runs` is off are today's state, open deviations of E-78 (sharpened 2026-12-22) that ML-17 and ML-18 of ADR-2020 and, for test runs, ML-19 of `runner-host-inventory.md` end, never a rule.
The switch
is no drain and stops nothing.

**Evacuating the device.**
Wait until its sessions end by themselves, or move them: stop the runner's service on the
device (the service manager of its installation, [runner-installation.md](runner-installation.md)).
After
`AGENT_HUB_DEVICE_FAILOVER_SECONDS` (default 300 s) the hub moves every task whose main session was live there to
another device and repeats an interrupted instruction (ADR-087 §3); the closed device is never a target.
Start the
service again after the maintenance: the device reconciles and stops what was moved.

**Undo.**

```sh
agent-platform device resume --device <device_id>
```

The device takes new sessions from the next placement on; waiting tasks are placed by the next scheduler run (at the
latest the 15 s sweep).
A device that stays closed for long is not reported by itself yet (follow-up: an alert for a
pause older than a limit).
