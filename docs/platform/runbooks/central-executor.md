# Central executor: installation, certification, naming, operation

A central executor is the principal of the platform that runs every credential function
([KONZEPT E-62](../KONZEPT.md#e-62), [ADR-538](../adr/538-a-runner-is-only-hardware.md) §1 and §2).
It runs on a host
the platform operates and is **never a runner device**: it provides no VM for sessions.
This runbook covers step P2 of
ADR-538 §7: with it the central executor takes the subscription logins and the checks (`claude.login`,
`credential.check`, `mailbox.check`), the measurement of every subscription's quota and the renewal of further
subscriptions.
The later steps (P3 model relay, P4 operations, P5 central platform key) add to it and get their own
sections here when they are built.

Nothing in this runbook happens by itself, and nothing changes on any device of today until its step 4 is done: a hub
and runner devices of this release behave as before while no valid central certificate names a device whose runner
announced a central function.

**Decisions of the owner** (ADR-538 §9):

- **D-538-2, which host runs the central executor - decided 2026-12-12, changed by the owner on 2026-12-16:** the hub host, never a runner device.
  In the owner's words: "nein, zentrale stelle ist [the hub host], niemals ein runner" and "auf [the hub host] löuft der agent api, das ist der hub, das ist die zentrale".
  The hub host must run the login VMs of the logins (hardware virtualization for Lima, the work image, room for parallel logins, ADR-100).
  Whoever controls the hub host reaches the central executor's keys and the credentials they open (ADR-538 §8, "Compromised hub host").
- **D-538-4, still open:** whether Claude Code of the two login ways runs as a process of that host (as built today)
  or in a login VM, like the login's browser.
- **D-538-1, still open - devices of an organization.**
  They are outside: for a device of an organization no function
  is central, it keeps measuring and renewing as today, and it hands nothing over.

## 1. Prerequisites

- The hub and every runner device of the environment run a release with ADR-538 step P2 (hub first, as every release:
  [platform-release.md](platform-release.md)).
  A runner device of an older release keeps a pending renewal it cannot
  write any more (§5 "A runner device of an older release").
- The host of D-538-2, the hub host, must meet the prerequisites of a platform device
  ([runner-installation.md §1](runner-installation.md#1-prerequisites)): macOS, Lima, the work image for the login VMs,
  Claude Code at the golden's pin and the `login` extra with Chromium - on this host these are **not** a legacy path:
  the login programs belong to the central executor (ADR-538 §2).
  This runbook does not state that the hub host meets them; which operating system the hub host runs is open for the owner.
  The host is the hub host: whoever controls it reaches every credential of the platform and the hub as well (ADR-538 §8, "Compromised central executor" and "Compromised hub host").
  The central executor runs there as a process of its own under an account of its own, shares no key with the hub, and its keys never enter the hub's process (ADR-538 §1).
- The platform root key is at hand for two steps: the certification and the central certificate
  ([platform-root-key.md](platform-root-key.md)).

## 2. Install

Install the runner program as on a platform device ([runner-installation.md §2 and §3](runner-installation.md#2-configuration)).
There is no setting of the role: the root names the central executor with the central certificate (step 4), the hub
sends it, and the program checks it against its own verified platform log (ADR-538 §1, ADR-820 §3).
Keep
`LOGIN_SANDBOX` at its default `vm`: the browser of a login runs in a login VM of this host, one per login, never as a
process of the host that holds the keys (ADR-538 §2, ADR-100 §3).
The login VMs are the host's work VMs of the scope
`login`; they need no setting of their own.

Every runner of this release announces the central functions it can take (`central.requests`,
`central.measurement`, and `central.relay` and `central.secrets` while `RELAY_URL` and `RELAY_LISTEN` are set); the hub uses them only for a device a valid central certificate names, so the announcement
alone changes nothing.
Since step P4 every runner also announces `central.revocation`, under the same rule.

Never name a host that provides VMs for sessions in a central certificate (step 4).

## 3. Enroll and certify

Exactly as a platform device ([device-certification.md §1](device-certification.md#1-platform-device)): platform
invitation, `agent-runner enroll`, `agent-hub platform certify`.
The device then joins every organization with platform
access by itself (ADR-471) and receives the platform key and the organization keys over the existing wraps, like every
certified platform device.
Wait until `agent-runner doctor` shows `hub` ok and the platform key is held
(`runner.platform_key` in the log), then do step 4 at once: until a central certificate names it, the host is an
ordinary platform device that reports its VM capacity and may receive sessions.
The hub host must take no session in that window (rule E-78, rule E-88 and the owner's words "niemals ein runner"); how that is prevented technically is open for the owner, and this runbook names no mechanism for it.

## 4. Name it: the central certificate

On the operator's machine, with the root key:

```sh
agent-hub platform central --device <device id>
```

The command signs the central certificate at the head of the platform log it verified itself and stores it at the hub
(audit `platform_central.put`); repeating it changes nothing.
Check:

```sh
agent-hub platform central          # lists the certificates and the devices whose certificate is valid
```

From this moment, once the executor's runner is connected:

- with its next reconcile the executor confirms the certificate itself (root signature, its own certification in its
  verified platform log with its own keys): from then on it reports no VM capacity and keeps no warm session VM, so the
  hub places no new session on it; `agent-runner doctor` on the host answers `hardware_only` ok `central_executor`
  (the credential functions belong here), and `login_cli` must be ok;
- the hub prefers it for the device requests that need a credential (`GET /v1/me/devices?purpose=`): new subscription
  logins, credential checks and mailbox checks of users of platform organizations go to it;
- the election of the device that measures and renews an owner's subscriptions runs among the central executors
  only, for every owner a central executor is eligible for; the runner devices of the platform are no longer named in
  `quota_poll_owners` for these owners;
- every runner device of the platform hands the renewals it had stored but not yet written to the central executor
  (sealed to its device key) and deletes each row once the executor confirmed it.
- every runner device of the platform hands the hashes of the GitHub tokens it minted (`runner.github_minted`) to the
  central executors that announced `central.revocation` and deletes each row once one of them kept it; from then on
  "GitHub trennen" revokes such a token at GitHub from the executor.

## 5. Verify

- What: The certificate is valid
  - Where: `agent-hub platform central`
  - Expected: the device under `valid`
- What: The flag
  - Where: log of any runner device after its next reconcile; `GET /v1/device/state`
  - Expected: `central.functions` names `measurement` and `requests`
- What: Measurement moved
  - Where: log of the executor, `runner.quota reported …`; "My subscriptions" in the web
  - Expected: readings keep arriving, none older than 30 minutes
- What: No measurement on runner devices
  - Where: log of a runner device
  - Expected: no new `runner.quota reported` for owners of platform organizations
- What: Hand-over
  - Where: log of a runner device: `runner.central handed_over id=…`, later `runner.renewal pending_dropped … reason=handed_over_written`; log of the executor: `runner.central taken …`, `runner.central confirmed … outcome=written`
  - Expected: every pending row is gone within a few minutes
- What: Audit
  - Where: audit of the hub
  - Expected: `renewal_handover.put` (runner device) and `renewal_handover.confirm` (executor) per handed renewal
- What: Minted GitHub tokens handed over
  - Where: log of a runner device: `runner.central minted_handing owner=… ref=…`, later `minted_handed_over … outcome=kept`; log of the executor: `runner.central minted_taken …`, `minted_confirmed … outcome=kept`; audit `minted_handover.put` and `minted_handover.confirm`
  - Expected: every row of `runner.github_minted` on a runner device is gone within a few minutes
- What: Nothing left
  - Where: `agent-runner doctor` on each runner device (`hardware_only`)
  - Expected: no `store:subscription_renewal`
- What: No minted tokens left
  - Where: `agent-runner doctor` on each runner device (`hardware_only`)
  - Expected: no `store:github_minted`
- What: Logins
  - Where: start a login of a further subscription in the web
  - Expected: the request goes to the executor (its log shows the login), the login VM starts on its host

**A hand-over that waits.**
`runner.central handover_waiting … reason=no_executor` on a runner device: the device
cannot confirm any central certificate itself (its copy of the platform log is behind, or the certificate is not
valid any more); it writes nothing and tries again every 30 s. `handover_failed … code=params_invalid`: the hub knows
no central executor of that owner among the ones the device sealed for; it resolves with the device's next reconcile.
`runner.central take_waiting … reason=sender_unknown` on the executor: its platform log does not know the sending
device yet; `reason=log_behind`: its platform log is behind the hub's head and does not confirm the sender's
signature yet (for example a sender certified again with new keys, ADR-471) - both resolve with its next reconcile.
`outcome=refused`: at the hub's platform-log head the hand-over did not verify or open on that executor (a
decertified sender, a broken seal).
The hub closes only that executor's copy; the sender keeps its row while another
copy - of another executor or of the same executor's newer certification - is still open.
Only once the newest copy
of every executor is refused does the sender drop its row
(`reason=handed_over_refused`), and that subscription needs a new login
([subscription-relogin.md](subscription-relogin.md)) - report such a case, it is not expected.

**A minted token that waits.**
`runner.central minted_waiting … reason=no_executor` or `minted_failed` on a runner device: as for a renewal above; the row stays, and the device still revokes the token itself on a disconnect.
`minted_take_waiting` on the executor resolves with its next reconcile; `minted_take_refused` closes only that executor's copy, and the runner device drops its row only once one executor kept it.
`minted_take_waiting … reason=record_unread` on the executor: no record in its cache opens to the handed token, and the owner's records are not read completely yet - a read failed (a refusal or transport error of the hub, a record that does not verify), or a listed record is missing, outdated or does not open.
It keeps the copy open, so the runner device keeps its row, and tries again with each reconcile.
Once every record the hub names for the owner is read and none holds the token (a reconnect replaced it), the executor keeps the hash and confirms `kept`, so such a copy does not stay open.
If it stays, check the executor's `runner.credentials` lines (`refresh_failed`, `identity_list_failed`, `identity_refresh_failed`).
`runner.central minted_refused` on a runner device: the newest copy of every executor was refused; the device keeps the row and revokes the token itself, and `hardware_only` keeps naming `store:github_minted`, so the strip waits - report such a case, it is not expected.

**A runner device of an older release.**
It does not hand over.
Once the measurement is central the hub refuses its
own write of a pending renewal (`403 forbidden`, `runner.renewal pending_kept … code=forbidden` in its log).
Update
the device ([platform-release.md](platform-release.md)); the row is handed over by the new release.
Never delete the
row by hand.

## 6. A second central executor

More than one central executor may run (ADR-538 §1).
The decision of 2026-12-16 (D-538-2) names the hub host only; where a second executor would run is open for the owner, and none is installed on another host until then.
Repeat steps 2 to 4 on the second host.
The election names one of
them per owner (the online one with the smallest device ID); a runner device seals each hand-over for every central
executor it confirms, and the first confirmation that ended the renewal (`written`, `gone`, `superseded`) ends it for
all; a refusal closes only the refusing executor's copy.
While every central executor of an owner is offline,
nobody measures or renews that owner's subscriptions - no runner device takes the duty back, because a renewal by two
parties loses the provider's refresh token (ADR-092 §2).
A full login's access token lives about eight hours and is
renewed 30 minutes before its end: an outage of the only central executor beyond that leaves sessions on further
subscriptions without a valid token until it returns.
Plan a second executor before the first one is the only way.

## 7. Way back

- **End the role:** decertify the device ([device-certification.md §3](device-certification.md#3-decertification-and-removal)).
  Its certificate is invalid at once; the hub keeps the stored certificate (nothing is deleted, rule E-66), the flag
  of the desired state is empty again while no other valid executor announced a function, the election of before
  holds (the runner devices measure and renew), and nothing is handed over any more.
  A decertification rotates keys
  as for every platform device (ADR-470 §2, ADR-471 §6).
  There is no setting on the host that ends the role: the
  device acts as central executor exactly while a valid central certificate names it (ADR-820 §3).
  A renewal the
  executor had taken but not yet written stays in its store; the runner device that handed it over still holds its
  own row and writes it itself (below).
- Residual of the minted GitHub tokens (step P4): an executor keeps each hash it kept only in its own `runner.github_minted`, so an executor that is replaced or emptied loses them, and only another executor that kept the same hash still revokes that token; the re-sealing of step P5 must carry these hashes to the central platform key (not built yet).
- A second residual: `github.revoke` forgets a remembered hash before it checks the device's eligibility for the owner, so an executor that loses its eligibility for an owner forgets a kept hash on the next purge, and a later disconnect revokes nothing there (not changed yet: it is live credential behaviour).
- Hand-overs nobody confirmed stay stored at the hub (ciphertext sealed to the executor's device key).
  After the way
  back the runner device that holds the row asks the hub again, is told that the owner is not measured centrally
  (`handed: false`) and writes the renewal itself.
- **Certify an executor again** (new keys under the same device ID, ADR-471): first check that no open hand-over is
  addressed to it, on the hub host:

  ```sql
  SELECT count(*) FROM hub.renewal_handover WHERE executor_id = '<device id>' AND confirmed_at IS NULL;
  ```

  Wait until it is 0 (the executor writes and confirms what it holds within a few minutes while it runs), then certify
  it and store its new central certificate (step 4).
  Should a copy sealed to its old keys still be open, nothing is
  lost: the hub no longer lists it to the executor, stores the runner device's copy for the new certification next to
  it (`executor_seq`), and tells the runner device `refused` only once the newest copy of every executor is refused -
  but the renewal waits until the runner devices' copies of the platform log show the new certification.

## 8. What P2 does not move yet

- The operator's subscription token files (`OPERATOR_SUBSCRIPTION_DIR`) and their quota, the platform key's spend
  (`OPENROUTER_KEY_FILE`) and the DFX key issuer stay on the runner devices that hold these files until step P3
  imports them as records ([operator-subscriptions.md](operator-subscriptions.md), [model-access.md](model-access.md)).
- Model access of sessions (P3), the operations with credentials (P4), the central platform key (P5) and the strip of
  the runner devices (P6, [runner-installation.md §7](runner-installation.md#7-strip-an-existing-runner-device)).
- A client may still address a login or a check to a runner device it names itself; the hub only prefers the central
  executor.
  The old path ends with the strip.

## 10. Image builds: the loop at the hub (P4, Q3, part B)

The hub runs the loop of the build rules ([ADR-538 section 4c](../adr/538-a-runner-is-only-hardware.md) points 2 and 3, job `centralbuilds.loop`, `agent_hub.centralbuilds`).
It reads the head of each rule's branch with its read-only App, keeps every state of a build in `hub.central_build` and orders the central executor's steps and the runner device's build.
Release order: the hub first, then the runner devices, then the central executor.

Built: the hub's loop, its states, the placement, the desired-state fields and the reports; the executor's steps (`agent_runner.central.builds`) with its setting `CENTRAL_BUILDS=on`; the device's build job (`agent_runner.ci.central_build`) with its `ci.job` rows; the archive channel kinds `ci_head` and `ci_image` of the chunked form.
Not built yet, it needs pull request #1384: the archive channel's transport and the report `central_channel`, the CI area's build without a repository, and the verification and records of pull request #1397 (`agent_runner.central.buildseams`).
Until both are merged the executor announces no `central.builds`, the devices announce no `ci.central_build`, and the hub orders no build, whatever the rules say.

The executor's setting (after #1384 and #1397, on the central executor only): `CENTRAL_BUILDS=on` in its runner configuration, then a restart of the runner.
Check: the executor's announced features name `central.builds` (`SELECT features FROM hub.device WHERE id = '<executor id>'`).
Way back: the setting removed and the runner restarted; the executor stops announcing `central.builds` and the hub orders no step and places no build any more.

Checks after the hub release, each read-only:

1. The job runs: the hub's log shows no error of `centralbuilds.loop`, and while no rule is in force it reads nothing.
2. A rule's branch is read: the hub's log shows `centralbuilds.read label=<label> head=<sha> failure=None ...` once per change of the read, and the audit row `central_build.read` carries the label and the head.
   A failed read shows `head=None`, GitHub's code (`failure=`), HTTP status (`status=`), the App account's quota (`remaining=`, `limit=`, `reset=` in UTC) and GitHub's message (`message=`) in the log line, once until it changes.
   The audit row `central_build.read` carries the same without the message, and `hub.central_build_read` keeps all of it.
   The codes: `not_configured` without the hub's read App, `not_found` for a branch the App cannot see or that does not exist, `rate_limited` or `throttled` while the account's quota is spent until `reset`.
3. A build's states: the audit rows `central_build.state` with the build's ID, the rule's label, the state and its reason, one per state, and the log line `centralbuilds.loop rows=<n>` of every pass that wrote some.
4. A build that waits names why by its newest row: `waiting` (no executor that announced `central.builds`, reported its channel and holds the rule's `registry_token` and `github_app` records), `placing` (no runner device of the platform with `ci.central_build` and room for the rule's cores), `error` with `unreachable`, `lost` or `executor_lost`.

Way back of the hub part: a hub release without it; the tables stay and nothing reads them, and the hub orders no build any more.
No device changes by it, and the channel tags stay on the last image pushed.
