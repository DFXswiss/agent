# Central executor: installation, certification, naming, operation

A central executor is the principal of the platform that runs every credential function
([KONZEPT E-62](../KONZEPT.md#e-62), [ADR-538](../adr/538-a-runner-is-only-hardware.md) §1 and §2).
It runs on a host
the platform operates and is **never a runner device**: it provides no VM for sessions.
This runbook covers step P2 of
ADR-538 §7: with it the central executor takes the checks (`credential.check`, `mailbox.check`), the measurement of every subscription's quota and the renewal of further
subscriptions.
**No subscription login runs on the hub host since 2027-01-02** (owner decision, [ADR-538](../adr/538-a-runner-is-only-hardware.md) §2a, rule [E-110](../KONZEPT.md#e-110)): a login runs in an ordinary work VM of a runner device.
Every sentence below about a login in a container on the hub host, its image or its Docker engine describes parts that no login reaches any more; a following pull request removes them.
Until then the host keeps `LOGIN_SANDBOX=container` and `LOGIN_CONTAINER_IMAGE`, because the runner starts on Linux only with them and the release script checks the image.
The later steps (P3 model relay, P4 operations, P5 central platform key) add to it and get their own
sections here when they are built.

Nothing in this runbook happens by itself, and nothing changes on any device of today until its step 4 is done: a hub
and runner devices of this release behave as before while no valid central certificate names a device whose runner
announced a central function.

**Decisions of the owner** (ADR-538 §9):

- **D-538-2, which host runs the central executor - decided 2026-12-12, changed by the owner on 2026-12-16:** the hub host, never a runner device.
  In the owner's words: "nein, zentrale stelle ist [the hub host], niemals ein runner" and "auf [the hub host] löuft der agent api, das ist der hub, das ist die zentrale".
  Whoever controls the hub host reaches the central executor's keys and the credentials they open (ADR-538 §8, "Compromised hub host").
- **The login sandbox on the hub host - the owner's words of 2026-12-16 and a proposal confirmed by the orchestrator on 2026-12-19 under the owner's standing rule** (ADR-538 §2).
  The owner's words (quoted verbatim): "ich kann nicht glauben dass es für sowas eine eigene vm braucht, und wenn dnn kannst ja ne extra lim vm dafür daneben aufbauen".
  They decide two things only: the owner doubts that a login needs a VM of its own, and if one is needed, it runs in a separate Lima VM next to the hub host.
  The container per login below is the proposal of pull request #1448, worked out on the orchestrator's request to propose a lighter way.
  The orchestrator confirmed it on 2026-12-19 under the owner's standing rule of that day that the agents choose the professional option on technical questions themselves and bring only business decisions (money, production, irreversible steps) to the owner.
  The owner may reverse it.
  Decided: the logins of the central executor do not run in nested VMs inside the hub host's VM.
  Each login runs in its own container on the hub host, which already runs Docker: one container per login, removed with the login, under its own unprivileged user.
  The container mounts and reaches none of the central executor's keys, the operator's secrets or another login's directory, and has its own network boundary: only the provider's sign-in pages and the login's mailbox, as the outside boundary of the work VMs allows.
  The token is still created by the login program in the central executor, never in the container.
  Reason: ADR-100 §3 wants every login in its own browser sandbox, separated from the other logins and from the central executor's keys; a container with its own user and no key mounts gives that separation for the minutes of a login.
  What it does not give compared to a VM is a kernel of its own: the container shares the hub host's kernel, so an escape through the kernel reaches the hub host; that is the remaining difference.
  Only if that difference is judged not enough, the login VMs run in a separate Lima VM next to the hub host's VM on the Mac that runs it, reached over the existing internal path and never nested; that needs its own VM definition in the operator's infrastructure records.
  The container mode is built as an opt-in setting, `LOGIN_SANDBOX=container` (pull request #1860, §2); nothing switches it on by itself.
  Building it confirms nothing: the confirmation is the orchestrator's of 2026-12-19 above, and the hub host's hold (§2) stays until a person has approved the activation of the container mode on the hub host.
- **D-538-4, still open:** whether Claude Code of the two login ways runs as a process of that host (as built today)
  or in a login VM, like the login's browser.
- **D-538-1, still open - devices of an organization.**
  They are outside: for a device of an organization no function
  is central, it keeps measuring and renewing as today, and it hands nothing over.
  Narrowed by the owner on 2026-12-21 (§13) for subscriptions: once a central executor takes the measurement, no device but a central executor measures or renews any subscription, of a person or of an organization, whatever its kind; no device but a central executor holds the key of a subscription an organization owns (ADR-1892 §6 as amended).
  An owner no central executor is eligible for is then measured by nobody until one is; this is the owner's order ("nichts anderess"), not an interim.

## 1. Prerequisites

- The hub and every runner device of the environment run a release with ADR-538 step P2 (hub first, as every release:
  [platform-release.md](platform-release.md)).
  A runner device of an older release keeps a pending renewal it cannot
  write any more (§5 "A runner device of an older release").
- The host of D-538-2 is the hub host.
  Of the prerequisites of a platform device ([runner-installation.md §1](runner-installation.md#1-prerequisites)) these apply inside it: Claude Code at the golden's pin and the `login` extra - on this host they are **not** a legacy path: the login programs belong to the central executor (ADR-538 §2).
  These do not apply inside it: macOS, and Lima with the work image for the login VMs, because no login VM runs inside the hub host.
  For the container mode of the logins the runner's service account needs a rootless Docker engine of its own (the host's rootful engine is never used for it), the `login` extra's Playwright and the local image of `src/agent_runner/login/image` built in that rootless engine for that Playwright version (§2).
  The hub host is a Lima VM (`vmType: vz`, aarch64, a Linux guest from Lima's `docker-rootful` template with Docker rootful, 8 CPU, 16 GiB) on a Mac Studio M3 Ultra running macOS, with Lima 2.3.0 on the Mac that runs it (the operator's infrastructure records).
  The operator measures the exact releases with `cat /etc/os-release` inside the hub host and `sw_vers` on the Mac that runs it.
  The hub host is itself a vz VM, so login VMs inside it would need nested virtualization, which neither the owner's words of 2026-12-16 nor the proposal above uses.
  The logins run in containers on the hub host (the proposal, confirmed by the orchestrator on 2026-12-19 under the owner's standing rule), or, if a VM is needed, in a separate Lima VM next to it on the Mac that runs it (the owner's words).
  The host is the hub host: whoever controls it reaches every credential of the platform and the hub as well (ADR-538 §8, "Compromised central executor" and "Compromised hub host").
  The central executor runs there as a process of its own under an account of its own, shares no key with the hub, and its keys never enter the hub's process (ADR-538 §1).
- The platform root key is at hand for two steps: the certification and the central certificate
  ([platform-root-key.md](platform-root-key.md)).

## 2. Install

**Since 2027-01-02** no login runs on this host (introduction): what this section says of logins on the host of a central executor, in a login VM or in a container, is the state before, and its Docker engine and image stay only until the following pull request removes them.

Install the runner program as on a platform device ([runner-installation.md §2 and §3](runner-installation.md#2-configuration)).
There is no setting of the role: the root names the central executor with the central certificate (step 4), the hub
sends it, and the program checks it against its own verified platform log (ADR-538 §1, ADR-820 §3).
On a host of a central executor that is not itself a VM, keep
`LOGIN_SANDBOX` at its default `vm`: the browser of a login runs in a login VM of this host, one per login, never as a
process of the host that holds the keys (ADR-538 §2, ADR-100 §3).
The login VMs are the host's work VMs of the scope
`login`; they need no setting of their own.
The hub host is itself a VM: there no login runs in a nested VM, and by the proposal above, confirmed by the orchestrator on 2026-12-19 under the owner's standing rule, the logins run in a container each.
That mode of `LOGIN_SANDBOX` is built (pull request #1860) and is used only where a person sets it (below).
(Ended on 2026-12-21 by the owner's approval below and §13; the rest of this paragraph describes the hold as it stood until then.)
Until the proposal is confirmed (the orchestrator's confirmation of 2026-12-19 above) and a person has approved its activation on the hub host, no subscription login runs on the hub host: the logins stay where they run today, on the runner devices, which keep them until P6.
For the hub host, step 3 (enrolment and certification) and step 4 (its central certificate) therefore wait for that confirmation and approval, and step 3 is done only when step 4 can follow at once.
The reason: once a valid central certificate names it, the hub prefers it for new subscription logins and the checks (§4), and without an approved sandbox it has none to run them in; certified without a central certificate it would be an ordinary platform device that may receive sessions (§3).
This hold is the decision of pull request #1448 in reply to a review finding, confirmed by the orchestrator on 2026-12-19 under the owner's standing rule; the owner may reverse it.
Pull request #1860 keeps it in force after the container mode was built, so that only a person's approval releases it.
**The owner gave that approval on 2026-12-21** (about 20:45 UTC, verbatim): "ich will jetzt die richtige lösung wo die abos auf dem hub gemanaged werden, nichts anderess" - the subscriptions are managed on the hub host, by the central executor, with nothing in between; the hold ends with it, and §13 is the order of the activation in production.
Its consequence: every central function needs a valid central certificate and no second central executor is allowed (§6).
So until the hold ends the measurement, the renewals, the hand-overs of renewals and of minted tokens, the relay and the operations of P4 that the central executor carries out (not those rule E-88 gives the hub) stay on the runner devices, and none of these functions of the central executor runs on the hub host.
The operator's secrets stay in their files on the runner devices, and no central secret is written before a valid central executor exists.

**The hub host's settings, once the hold ends** (pull request #1860; nothing here is done before then):

- The runner admits a Linux host only on aarch64 and only with `LOGIN_SANDBOX=container`; any other Linux setting answers `unsupported_os`, and macOS refuses `container`.
- With it the host runs no VM of any kind, whatever the hub or a central certificate says: its Lima answers every call as missing, it keeps no warm VM, reports no VM capacity and no VM, has no work VMs and announces none of `ci.central_build`, `ci.placed_check`, `ci.measuring` and `ci.hub_check`.
- It refuses the settings of VMs and of the operator's secret files (`config.CONTAINER_HOST_REFUSED`: `GOLDEN_TEMPLATE`, `WORKVM_TEMPLATE`, `WORKVM_SLOTS_SELF`, `MAC_MDM_COMMAND`, the `OPERATOR_*` settings, `OPENROUTER_KEY_FILE` and `OPENROUTER_MANAGEMENT_KEY_FILE`).
- The service account: a dedicated account (for example `agentrun`) that is not root and in no group of `config.PRIVILEGED_GROUPS` (`root`, `sudo`, `wheel`, `admin`, `docker`, `lxd`, `incus-admin`, `libvirt`, `disk`, `shadow`), with no sudo rule and no access to the host's rootful Docker socket.
  Its rootless Docker engine, as root once: `apt-get install uidmap dbus-user-session` plus Docker's rootless extras, a range in `/etc/subuid` and `/etc/subgid` for the account, `loginctl enable-linger <account>`, and the cgroup controllers `cpu`, `memory` and `pids` delegated to user services (a drop-in `Delegate=cpu cpuset io memory pids` for `user@.service`), so the container's bounds apply.
  Then, as the account: `dockerd-rootless-setuptool.sh install` and `systemctl --user enable --now docker`; its socket is `/run/user/<uid>/docker.sock`.
- The image: as the service account, `docker build --build-arg PLAYWRIGHT_VERSION=<version of the login extra's playwright> src/agent_runner/login/image` in a checkout of the release, so the image lies in its rootless engine; its ID (`docker image inspect --format '{{.Id}}' <image>`, `sha256:<64 hex>`) is `LOGIN_CONTAINER_IMAGE`.
  The runner never pulls an image and refuses one whose label `agent.login.playwright` is not its own Playwright version.
  It also refuses an image without the label `agent.login.screen=window` (`image_screen`): since 2026-12-24 the image's browser runs with a window on its own Xvfb, as the login VM's does, because the provider repeated its check for humans after every answer to the headless browser of the images before; rebuild such an image.
  An image with the label `agent.login.vnc=x11vnc` (built since 2026-12-27) also offers the screen of a waiting check for humans to its person (ADR-106 section 2).
  An image without that label is not refused: its logins run with the picture with clicks alone, and the runner logs `container_without_vnc`; rebuild it to get the screen.
- The service: as root, `agent-runner service install --user <account> --profile platform` with the settings above in the environment; it writes `/etc/systemd/system/agent-runner.service`, which runs the daemon as the account with no capability and no new privilege, and enables and starts it.
  It refuses an account that is root or privileged (`service_user_privileged`), without linger (`service_linger_missing`) or without its rootless engine (`docker_rootless_missing`); on this host the profile installs only the login extra, no browser on the host and no sudo rule of the profiler.
  `agent-runner service uninstall`, as root with at least `AGENT_RUNNER_LOGIN_SANDBOX=container` and `AGENT_RUNNER_LOGIN_CONTAINER_IMAGE` in the environment (§13.4), stops and removes the unit.
- Each login then gets one container in that rootless engine: its own unprivileged user, every capability dropped, `no-new-privileges`, a read-only root file system, no network of its own and no mount but one directory of that login, read-only, with two sockets the executor serves.
  The container dials into one of them only once its browser server listens, and that server answers only on a random path of the login, which the executor's local bridge also requires.
  The bounds are 2 cores, 2 GiB without swap, 512 processes and 512 MiB of shared memory; the executor reads them back from the container's own cgroup, so the controllers `cpu`, `memory` and `pids` must be delegated (above).
  The browser reaches the internet only through the executor's proxy on one of them, which takes HTTPS only to the provider's sign-in hosts of `login.container.SIGNIN_HOSTS` and the fixed hosts the sign-in pages embed (`login.container.proxy_host`).
  It refuses every other name before it is resolved and every address that is not public; the login's mailbox is read by the executor over IMAP, not by the browser.
  The container sees no key, store, setting or socket of the executor and no other login; the executor reads it back after the start and removes it unless every restriction holds.
  It is removed when the login ends, fails or is cancelled, and a container a former process left is removed before the next login.
- The executor calls Docker only through the account's own rootless socket, and refuses to call it at all as root, in a privileged group, while the host's rootful socket is reachable, with a socket another account owns or may open, or with an engine that does not report `rootless`.
- Check, as the service account with the unit's environment and interpreter (the hub host's doctor, §13.4): `agent-runner doctor` answers `os` ok `linux-container` and `login_container` ok `ready`, or the reason it refuses.
  The reasons: `account_root`, `account_privileged`, `rootful_reachable`, `engine_missing`, `engine_unsafe`, `docker_client_unsafe`, `docker_timeout`, `docker_unavailable`, `docker_platform`, `docker_seccomp`, `docker_not_rootless`, `image_missing`, `image_version`, `image_screen`, `image_unset`.

Every runner of this release announces the central functions it can take (`central.requests`,
`central.measurement`, and `central.relay` and `central.secrets` while `RELAY_URL` and `RELAY_LISTEN` are set); the hub uses them only for a device a valid central certificate names, so the announcement
alone changes nothing.
Since step P4 every runner also announces `central.revocation`, under the same rule.
Since 2026-12-29 it also announces `central.program_renewal`, under the same rule: the executor takes the handed-over renewals of ChatGPT logins as well.
Since pull request #4350 it also announces `central.renewal_freshness`: the hub gives a renewal it opened again only to an executor with it, and such a renewal waits until the executor is updated.
Update the executor before the runner devices: until it announces `central.program_renewal` each runner device writes those renewals itself, and while the measurement runs centrally the hub takes such a write only from the device that claimed the renewal; any other row waits for the updated executor.

Never name a host that provides VMs for sessions in a central certificate (step 4).

## 3. Enroll and certify

On the hub host this step waited too (§2): no enrolment and no certification before the hold of §2 ends and step 4 can follow at once.
The hold ended on 2026-12-21 (§2); in production the hub host was found enrolled and certified already, and §13.4 and §13.5 replace this step there.

Exactly as a platform device ([device-certification.md §1](device-certification.md#1-platform-device)): platform
invitation, `agent-runner enroll --platform`, `agent-hub platform certify-pending --key-file <root key file> --hub https://<hub> --device <device id>`.
On a Linux host of a central executor every `agent-runner` command of this section and of §4 runs as the hub host's doctor of §13.4 says (the unit's environment and interpreter).
The device then joins every organization with platform
access by itself (ADR-471) and receives the platform key and the organization keys over the existing wraps, like every
certified platform device.
Wait until `agent-runner doctor` shows `hub` ok and the platform key is held
(`runner.platform_key` in the log), then do step 4 at once: until a central certificate names it, the host is an
ordinary platform device that reports its VM capacity and may receive sessions.
The hub host must take no session in that window (rule E-78, rule E-88 and the owner's words "niemals ein runner"); how that is prevented technically is open for the owner, and this runbook names no mechanism for it.

## 4. Name it: the central certificate

On the hub host this step waited until the hold of §2 ends: a valid central certificate makes the hub send new subscription logins and the checks to the host (below), and until then no login may run there.
The hold ended on 2026-12-21 (§2); in production §13.5 is this step.
Every central function needs this certificate, so until then the measurement, the renewals, the hand-overs of renewals and of minted tokens, the relay and the operations of P4 that the central executor carries out (not those rule E-88 gives the hub) stay on the runner devices.
The operator's secrets stay in their files on the runner devices, and no central secret is written before a valid central executor exists.

On the operator's machine, with the root key:

```sh
agent-hub platform central --key-file <root key file> --hub https://<hub> --device <device id>
```

The command signs the central certificate at the head of the platform log it verified itself and stores it at the hub
(audit `platform_central.put`); repeating it changes nothing.
It prints `central certificate of <device id> at seq <n> stored`; the command has no listing form (`--device` is required).
Check: `SELECT device_id, seq FROM hub.central_certificate WHERE device_id = '<device id>'` names the stored row, and its validity shows in `central.functions` of `GET /v1/device/state` (§5).

From this moment, once the executor's runner is connected:

- with its next reconcile the executor confirms the certificate itself (root signature, its own certification in its
  verified platform log with its own keys): from then on it reports no VM capacity and keeps no warm session VM, so the
  hub places no new session on it; `agent-runner doctor` on the host answers `hardware_only` ok `central_executor`
  (the credential functions belong here), and `login_cli` must be ok;
- the hub prefers it for the checks (`GET /v1/me/devices?purpose=credential_check`): credential checks and mailbox checks of users of platform organizations go to it;
  a new subscription login never does, it goes to a runner device (ADR-538 §2a);
- it alone gives the GitHub approval that goes with a release approval of DFXswiss/agent (`github.release_review`, ADR-1821 section 7), written by the GitHub App `dfx-agent`, whose company record it must be able to open (section 13); while none is online, a release merges only when GitHub has a review already, else the person approves again;
- it alone carries out a person's own act on GitHub with the person's connected account (`github.person_act`, [ADR-3726](../adr/3726-what-a-person-may-do-on-github-works-on-the-platform.md)), a release past open conditions included; while none is online, the page says so when the person confirms an act, and a signed release approval waits to be sent again;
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
  - Where: `agent-runner doctor` on the executor (on the hub host: the hub host's doctor of §13.4); `GET /v1/device/state` of any runner device
  - Expected: `hardware_only` ok `central_executor` on the executor; `central.functions` is not empty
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
  - Where: log of a runner device: `runner.central handed_over id=…`, later `runner.renewal pending_dropped … reason=handed_over_written` (`program_pending_dropped` for a ChatGPT login); log of the executor: `runner.central taken …`, `runner.central confirmed … outcome=written`
  - Expected: every pending row is gone within a few minutes
- What: Audit
  - Where: audit of the hub
  - Expected: `renewal_handover.put` (runner device) and `renewal_handover.confirm` (executor) per handed renewal
- What: Minted GitHub tokens handed over
  - Where: log of a runner device: `runner.central minted_handing owner=… ref=…`, later `minted_handed_over … outcome=kept`; log of the executor: `runner.central minted_taken …`, `minted_confirmed … outcome=kept`; audit `minted_handover.put` and `minted_handover.confirm`
  - Expected: every row of `runner.github_minted` on a runner device is gone within a few minutes
- What: Nothing left
  - Where: `agent-runner doctor` on each runner device (`hardware_only`)
  - Expected: no `store:subscription_renewal` and no `store:program_renewal`
- What: No minted tokens left
  - Where: `agent-runner doctor` on each runner device (`hardware_only`)
  - Expected: no `store:github_minted`
- What: Logins
  - Where: start a login of a further subscription in the web
  - Expected: the request goes to a runner device (its log shows the login, `runner.workvm created … scope=login` and the deletion with `login_ended`); the executor's log shows no new `container_started` and no `runner.unattended started`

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
No second central executor now: by D-538-2 as changed on 2026-12-16 the central executor runs only on the hub host, and a second one would be a new decision of the owner (answered on 2026-12-16 by the orchestrator under the owner's delegation of that day).
Only after such a decision: repeat steps 2 to 4 on the second host.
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
  of the desired state is empty again while no other valid executor announced a function, and nothing is handed over
  any more.
  Until 2026-12-21 the election of before then held (the runner devices measured and renewed); by the owner's order of
  2026-12-21 (§13) no runner device takes the duty back: while no central executor is valid, nobody measures or renews
  any subscription (ADR-092 §2).
  The code of §13.1 gate 3 must hold this also after a decertification, not only while an executor is valid; until it
  is released, a decertification gives persons' subscriptions back to the election of before, which the operator
  avoids.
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
  sealed to its valid certification, on the hub host:

  ```sql
  SELECT count(*) FILTER (WHERE NOT h.reopened) AS open, count(*) FILTER (WHERE h.reopened) AS opened_again
    FROM hub.renewal_handover h JOIN hub.device d ON d.id = h.executor_id
   WHERE h.executor_id = '<device id>' AND h.executor_seq = d.certified_seq AND (h.confirmed_at IS NULL OR h.reopened);
  ```

  A copy sealed to an older certification is not counted: the executor cannot open it any more, so it never ends by
  itself.
  Wait until both are 0 (the executor writes and confirms what it holds within a few minutes while it runs), then certify
  it and store its new central certificate (step 4).
  `opened_again` stays above 0 while the executor runs a release without `central.renewal_freshness`: update its runner
  first, because after the new certification nobody can open those copies and the sender may hold none any more.
  Should a copy sealed to its old keys still be open, nothing is
  lost: the hub no longer lists it to the executor, stores the runner device's copy for the new certification next to
  it (`executor_seq`), and tells the runner device `refused` only once the newest copy of every executor is refused -
  but the renewal waits until the runner devices' copies of the platform log show the new certification.
- **Renewals opened again that wait** (`reopened`, ADR-538 section 7): check them after every update of the executors,
  and whenever a login is not renewed although its device is online:

  ```sql
  SELECT h.id, h.subscription_id, h.device_id AS sender, h.executor_id, h.reopened_at,
         h.executor_seq = d.certified_seq AS can_open,
         'central.renewal_freshness' = ANY(d.features) AS compares,
         h.reopened_at + interval '7 days' AS claims_wait_until
    FROM hub.renewal_handover h JOIN hub.device d ON d.id = h.executor_id
   WHERE h.reopened ORDER BY h.reopened_at, h.id;
  ```

  A row with `can_open` and `compares` ends within a few minutes while its executor runs.
  Does it not, the executor's runner is one of #4350 or was set back: it does not name its abilities in its requests (`Agent-Renewal-Features`), and the row waits for the update of that runner as well.
  Without `compares` it waits for the update of the executor's runner; do that before `claims_wait_until`, because until
  then no device asks the provider with the replaced refresh token.
  Without `can_open` it ends only with another copy of the same renewal, which the sender hands over while it still
  holds its own row.
  Unless it was stored after `reopened_at`, it holds the claims back for 24 hours after the executor's new certification, not until `claims_wait_until`.
  When no copy of the renewal can be opened, it is not recovered, and the person signs in again if the
  login no longer works.

## 8. What P2 does not move yet

- The platform key's spend
  (`OPENROUTER_KEY_FILE`) and the DFX key issuer stay on the runner devices that hold these files until step P3
  imports them as records ([model-access.md](model-access.md)).
  The operator's subscriptions are further subscriptions like every other one: a token file on a device is none since 2026-12-27 ([operator-subscriptions.md](operator-subscriptions.md)).
- Model access of sessions (P3), the operations with credentials (P4), the central platform key (P5) and the strip of
  the runner devices (P6, [runner-installation.md §7](runner-installation.md#7-strip-an-existing-runner-device)).
- A client may still address a check to a runner device it names itself; the hub only prefers the central
  executor.
  The old path ends with the strip.
- The subscription logins: they run on the runner devices and stay there (ADR-538 §2a).
- A subscription the platform cannot renew any more: the executor starts no login, reports the need with the blocker `manual`, and its owner logs it in ([subscription-relogin.md](subscription-relogin.md)).

## 9. Image builds (P4, Q3)

The image builds of branch heads for DEV and STG are to be scheduled by the hub, with their credential steps at the central executor ([ADR-538](../adr/538-a-runner-is-only-hardware.md) section 4c, spec 16 §18.8).
This section holds the records: the two central secrets and the build rules (ADR-538 section 4c point 1); the hub's loop, the executor's steps, the build VM and the archives (section 4c points 2 to 5) are section 10.
The CI controller on a pool device builds nothing and refuses build rules and registry tokens (`build_rule_central`, [ci-controller.md, "Build rule"](ci-controller.md#build-rule-the-container-images-of-dev-and-stg)).
The operator writes two kinds of central secret with `agent-hub platform secret`, each signed by the platform root and sealed to every valid central executor, and the build rules with `agent-hub platform build-rule`, each signed by the platform root and stored in clear at the hub; one command per record.
The two central secrets serve the branch rules only: an external image rule (step 6) takes its credentials only from the secrets socket of the executor's own device (section 9a), never from a central secret.
A token or a key is read only from standard input (`--file -`) or from a file, never from an argument, so it is in no shell history or process list.
Run the commands where the root key lies (`--key-file`); `<hub>` is the hub's address.

**Release order.**
The hub first (it takes the two kinds and the build rules, hub migration `20261216102453_central_build_records`), then the runner devices, then the central executor.
Nothing is built before the root signed a build rule.

**1. The registry token.**
Create a new token for the central executor at the registry, never the token of a pool device, with read and write on exactly the image repositories of the build rules (at Docker Hub: the organization's **Settings → Access tokens → Generate access token**, **Repository access** only those repositories, permission **Read & Write**); copy it once.

```sh
agent-hub platform secret --key-file <root key file> --hub <hub> --kind registry \
  --name registry-1.docker.io --username <account> --token-host auth.docker.io --file -
```

Paste the token, press Enter, then Ctrl-D.
- Check: the command prints `secret registry_token registry-1.docker.io version <n>: <executor id>:stored` for every central executor; a refusal names its code (`secret_invalid`, `body_invalid`, `name_invalid`, `no_central_executor`).
- Way back: `agent-hub platform secret --key-file <root key file> --hub <hub> --kind registry --name registry-1.docker.io --remove` (only these options: a new version without the token), and the token revoked at the registry.

**2. The GitHub App of the image builds.**
Since the owner's decision of 2026-12-19 that every GitHub function of the Agent runs under the one existing App "DFX Agent" ([hub-only-merge-github-enforcement.md](hub-only-merge-github-enforcement.md)), an owner creates no new App for the builds; the steps below describe the builds' own App as it exists until the single-App work retires it.
After that the central executor signs with a key of its own of "DFX Agent" (the App "agent CI" named below), with tokens narrowed to Contents read and Metadata read.
The builds use a dedicated GitHub App of their own, never the App "agent CI" of the CI controller: its key can read the code of the build rules' repositories and nothing else.
An owner of the GitHub organization of the repositories creates it from a manifest (**Settings → Developer settings → GitHub Apps → New GitHub App**, or `POST https://github.com/organizations/<org>/settings/apps/new` with the manifest).
- Permissions: the repository permissions **Contents: Read-only** and **Metadata: Read-only** only, no organization or account permission, no webhook, no event; installable only on this account.
- Installation: **Install App** with **Only select repositories**, exactly the repositories the build rules name and no other; a later rule on another repository adds that repository to the installation first.
- Check: the App's page shows only those two permissions, and its installation lists only those repositories.
- Way back: remove a repository from the installation (its rules then build nothing), or uninstall and delete the App at GitHub, which ends every key of it.

**3. The key of that App.**
Generate a private key for the central executor in the App's settings (**Private keys → Generate a private key**); the executor reads only the head and the tarball of a rule's branch with it, through installation tokens narrowed to the rule's repository.
Never move the key file of a pool device, which stays where it is until the strip deletes it at GitHub (ADR-538 section 6).

```sh
agent-hub platform secret --key-file <root key file> --hub <hub> --kind github-app \
  --name <app slug> --app-id <app id> --file -
```

Paste the key in PEM form, then Ctrl-D, or name the downloaded file with `--file <path>` and delete the file afterwards.
- Check: `secret github_app <app slug> version <n>: <executor id>:stored`.
- Way back: `agent-hub platform secret --key-file <root key file> --hub <hub> --kind github-app --name <app slug> --remove` (only these options: a new version without the key), and the key deleted in the App's settings at GitHub.

**4. The hub's read-only App on the rules' repositories.**
The hub reads the head of every rule's branch with its own read-only GitHub App ([hub-operation.md §2.1](hub-operation.md#21-the-reader-of-the-core-repositories-pull-requests-adr-1137-rule-e-83), ADR-1137), never with the App of step 2.
An owner of the GitHub organization adds every repository a build rule names to that App's installation (**Settings → GitHub Apps → the hub's App → Configure → Repository access**, **Only select repositories**); it needs no permission beyond the ones it has.
- Check: the installation lists the repository; once a rule of step 5 is stored, the hub's loop (section 10) shows the head of its branch, or GitHub's error for a repository it cannot read, as its check 2 says.
- Way back: remove the repository from the installation, unless the hub reads it for another reason (a core repository of `docs/a38.md` stays); the rule's builds then stop with GitHub's error until the rule is removed (step 5).

**5. A build rule.**

```sh
agent-hub platform build-rule --key-file <root key file> --hub <hub> --label <label> --task <fixed task id> \
  --repo <owner>/<name> --branch <branch> --app <app slug> --registry registry-1.docker.io \
  --image <namespace>/<image> --tag <channel tag> --cpus <cores> [--timeout-seconds <s>] [--max-bytes <bytes>]
```

- The command refuses before it signs, and the hub before it stores:
  - `build_branch_production`: `main`, `master`, `HEAD` or a name that may resolve to another branch, any case;
  - `build_tag_reserved`: `latest`, or a tag of the form of a commit SHA;
  - `vm_size_invalid`: `--cpus` is no size of `contracts/vm/packages.json`;
  - `build_rule_invalid`: a field out of form;
  - `build_rule_conflict`: another rule in force names the image and tag, the image from another repository, or the same branch of the same repository;
  - `label_taken` (the hub only): a version of another rule's ID carried the label once, so a label belongs to one rule for good and a removed rule comes back under its own ID;
  - `label_changed` (the hub only): the version renames its rule (a label stays with its rule);
  - `task_unknown` (the hub only): the hub knows no task `--task`, the repository's fixed task the build VM belongs to and is billed to.
- Defaults: `--timeout-seconds` 3600, `--max-bytes` 8 GiB.
- Check: the command prints `build-rule <label> version <n>: stored`; a refusal prints `refused (<code>)` and ends with exit status 1.
- Way back: the same command with `--label <label> --remove` and no other option: a new version with `removed`, which ends the rule; the channel tag stays on the last image pushed.

**6. An external image rule** (amendment of #1632).
It builds a third party's source from a recipe directory of the rule's repository: a `Dockerfile` and a `build.conf` with the lines `REPO=<git URL>`, `TAG=<tag>`, `COMMIT=<40 hex>`, `REVISION=<n>` and `IMAGE=<namespace>/<image>` (read as text, never sourced).
`build.conf` may hold blank lines and `#` comments of any UTF-8 text; each value is `KEY=VALUE` without quotes or blank space, and `IMAGE` names the repository without tag or digest.
The build passes `--build-arg CARGO_BUILD_JOBS=<cores of the build VM>`, which a recipe that declares `ARG CARGO_BUILD_JOBS` uses and every other recipe ignores.

Example, the rule `breez-lnurl`: the operator's recipe repository, branch `develop`, path `infrastructure/images/breez-lnurl`, whose `build.conf` at ccac3706 holds `REPO=https://github.com/breez/spark-sdk.git`, `TAG=0.28.3`, `COMMIT=a273276885f94cdc52366b9c85993648cd1d7445`, `REVISION=1`, `IMAGE=dfxswiss/breez-lnurl`.
Its revision tag is `0.28.3-a2732768-r1`; an older `build.conf` of the same image elsewhere in that repository keeps its local image name on purpose and is no recipe of a rule.

```sh
agent-hub platform build-rule --key-file <root key file> --hub <hub> --label <label> --kind external \
  --task <fixed task id> --repo <owner>/<name> --branch <branch> --path <recipe directory> \
  --source <git URL> [--source <git URL> ...] --app <app slug> --registry registry-1.docker.io \
  --image <namespace>/<image> --app-id <app id> --token-host auth.docker.io --cpus <cores> \
  [--fail-on critical] [--registry-token-name REGISTRY_TOKEN] [--registry-username-name REGISTRY_USERNAME] \
  [--signing-key-name IMAGE_SIGNING_KEY] [--app-key-name BUILD_APP_KEY] [--timeout-seconds <s>] [--max-bytes <bytes>]
```

- The rule's `credentials` name the secrets socket of the executor's device as the only source and the names of the four values there (defaults in brackets); `--app` and `--registry` name the App's slug and the registry host, not a central secret.
- The hub needs no record for the rule: it starts the build's `judge` on an executor that announces `central.builds.socket` (section 9a), and while none does the build waits with the reason `no_socket_executor`.

- `--tag` is refused: the image's tags are the immutable revision tags `<TAG>-<sha8 of COMMIT>-r<REVISION>`, written once and never again with another digest, never `latest`.
- A new image of the recipe needs a new `REVISION` (or a new `TAG` and `COMMIT`) in `build.conf`: a head whose revision tag exists already is `unchanged` and builds nothing.
- The command and the hub refuse as in step 5, and `build_rule_invalid` also for a `--path` with `..`, a `--source` that is no `https` URL without credential, port or query, more than 16 sources, a `--fail-on` other than `low`, `medium`, `high` or `critical` (default `critical`), and `--tag`.
- `build_rule_conflict` also when another rule names the image (an external image is built by one rule only), or another external rule names the same recipe directory of the same branch.
- The executor refuses a build in the step `judge` or `fetch` with: `recipe_missing`, `build_conf_invalid` (a key missing or twice, a short SHA, a value out of form), `source_not_allowed` (`REPO` is no `--source`), `build_conf_image` (`IMAGE` is not `--image`), `from_unpinned`, `cargo_unlocked` (a cargo build without `--locked`).
  `from_unpinned` is an image of a `FROM`, `COPY --from`, `ADD --from`, `RUN --mount` or the frontend that is neither pinned by digest nor an earlier stage.
  A `RUN --mount` spec is read as BuildKit's CSV, with quoted fields and its keys in any case; a spec BuildKit could not read (a stray `"`) is `build_conf_invalid`.
  A cargo build (the word `cargo` and later `build`, `install` or `b` in one command; commands end at `&&`, `||`, `;`, `|`, `&` other than in `&>`, and a newline) must prove its lock literally, in the shell and the exec form: plain words only (letters, digits, blanks and `-_./=:,+@%^`), as `[NAME=value ...] cargo [options] build|install|b ... --locked ...`.
  A `SHELL` is `build_conf_invalid` unless it is `["/bin/sh", "-c"]` or alike: `/bin/` or `/usr/bin/` `sh`, `bash`, `ash` or `dash`, only `-e`, `-u`, `-x` or `-o pipefail`, and `-c` last (for example `["/bin/bash", "-o", "pipefail", "-c"]`).
  A quote, `$` (also `-j $(nproc)`), redirection, backtick, glob or comment in that command, or a shell or other program running cargo (`sh -c '...'`, `env cargo ...`, also an option word holding cargo such as `env -Scargo build`), is `cargo_unlocked`: write the build as a plain command.
  Fail closed, any command with the word `cargo` and such a character after it counts as a cargo build, also one without a build such as `echo "installing cargo"`: keep quotes and `$` out of commands that name cargo.
  The frontend is found as BuildKit v0.29.0 finds it: after a BOM and a `#!` line, a `#` or `//` syntax directive, or the `syntax` of a JSON document; a JSON document or a Dockerfile without `FROM` is `build_conf_invalid`.
  It also refuses with `source_tag_missing`, `source_tag_moved` (the tag no longer names `COMMIT` on the source remote), `source_commit_mismatch`.
- Every step first reads the socket (section 9a) and refuses before anything else without its answer: `credential_socket_unavailable`, `credential_socket_invalid`, `credential_missing`.
- It refuses the built image in the step `publish` with: the archive checks of `publish.check_archive` (one manifest, `linux/arm64`), `image_user_root` (the user is not a numeric uid other than 0, such as `USER 10001:10001`; a name is refused),
  `image_label_mismatch` (the labels `org.opencontainers.image.revision`, `.version`, `.source` are not `COMMIT`, `TAG`, `REPO`), `sbom_missing`, `scan_missing`, `scan_finding` (a finding of `--fail-on` or above).
  It also refuses with `revision_tag_bound`, `signature_invalid`, `digest_mismatch`.
- Check: the command prints `build-rule <label> version <n>: stored`; after a build, `agent-hub platform central-builds --key-file <root key file> --hub <hub>` prints `<label> <image>@sha256:<digest> tag <revision tag> head <recipe head> at <time>` - the reference a consumer pins (also in the audit row `central_build.state` of the row `published`).
- Way back: `--label <label> --remove` as in step 5; the revision tags and their signatures stay at the registry, and every consumer stays on the digest it pins.
- Promotion to another environment is the consumer's change of the pinned digest to exactly that digest; nothing is built again per environment.
- A consumer verifies an image by the digest that `published` names, with the signing key's public key only and no transparency log, because the executor writes no log entry (`agent_runner.ci.signing`).
  The command is `cosign verify --key image-signing.pub --insecure-ignore-tlog=true docker.io/<namespace>/<image>@sha256:<digest>` (cosign 2.x, verified with 2.6.1); cosign 3.x deprecates `--insecure-ignore-tlog` in favour of `--rekor-threshold=0`.
  It checks the signature under the tag `sha256-<digest hex>.sig` of the same repository and that the signed payload names exactly that digest; a consumer pins the digest, never the tag.
  `image-signing.pub` is the P-256 public key in PEM form, `SubjectPublicKeyInfo` (`-----BEGIN PUBLIC KEY-----`), as `openssl pkey -pubout` writes it (section 9a step 3); it is no secret.

**Check of the whole.**
The valid central executors are the devices of `hub.central_certificate` whose runner shows `hardware_only` ok `central_executor` (§5); every one of them must appear in the line of each `secret` command.
After a new central executor is named (section 4), run each `secret` command again: it seals the newest value for it as well; the build rules need nothing, the hub keeps them.

## 9a. The credentials of the external image rules: the executor device's secrets socket

Under the operator's credentials policy the four values of an external image rule - the registry token, its account, the image signing key and the private key of the builds' GitHub App - exist once, encrypted for exactly one recipient: the attested YubiKey of the central executor's own device.
They use DFX's established per-device mechanism of the operator's per-device secrets repository (its `secrets/README.md`).
One age file per value; a launchd LaunchDaemon on the Mac decrypts them per connection with the YubiKey and serves `NAME=value` lines on a Unix socket (`bin/serve.sh`), plaintext only in memory (the secrets-socket runbook of a device there).
No value goes to the hub (not even sealed), to the Vault or to a GitHub secret, and the executor never falls back to a central secret.

**The gap (2026-12-18).**
The central executor runs on the hub host (D-538-2), a Lima VM on a Mac Studio (section 1).
That device has no entry `secrets/devices/<device>` in the operator's per-device secrets repository (no attested YubiKey recipient: no `device.conf`, `recipient.txt` or attestation), no age ciphertexts of the four values, and no secrets socket or LaunchDaemon, and the executor's `BUILD_CREDENTIALS_SOCKET` is unset.
So every step of an external rule is refused (`credential_socket_unavailable`) and nothing is built or published until an admin carries out the steps below; the branch rules are unaffected.

**Steps of an admin** (in the operator's per-device secrets repository, each by a pull request there, as its runbooks do for the devices enrolled already):

1. The device's attested age recipient: a YubiKey at the Mac of the hub host, a P-256 key generated in a retired PIV slot (normally 82) with `age-plugin-yubikey --type tag`, PIN policy ONCE, touch policy NEVER (step 2 of the secrets-socket runbook of an enrolled device there).
   Then, by one pull request, `secrets/devices/<device>/device.conf` (device, YubiKey model, serial, firmware, `AGE_SLOT`, `AGE_TYPE=tag`, the policies), `recipient.txt` (exactly one `age1tag1…`), `attestation/slot.pem` and `attestation/f9.pem`, checked by the layout test.
2. The registry token and its account, each by `add-secret` for that device into one stack (for example `secrets/<device>/image-builds/`), from a pipe, never as an argument.
   `<command that prints the token> | secrets/bin/add-secret <device> image-builds REGISTRY_TOKEN`, and the same for `REGISTRY_USERNAME`; the token is a new one, issued at the registry for this executor only, with read and write on exactly the images of the external rules.
3. The image signing key: generated on the Mac of the hub host, piped as the base64 of its PEM text into `add-secret`, and only its public key kept for the consumers, with no file of the private key left behind:
   `k=$(openssl genpkey -algorithm EC -pkeyopt ec_paramgen_curve:P-256)` then `printf '%s\n' "$k" | openssl pkey -pubout >image-signing.pub`, `printf '%s\n' "$k" | base64 | tr -d '\n' | secrets/bin/add-secret <device> image-builds IMAGE_SIGNING_KEY`, `unset k`.
4. The builds App's private key (section 9 step 2's App, Contents and Metadata read only): a new key generated in the App's settings for this executor, piped as `base64 <downloaded file> | tr -d '\n' | secrets/bin/add-secret <device> image-builds BUILD_APP_KEY`, the downloaded file deleted afterwards.
5. The socket: a LaunchDaemon like `local.secrets-<stack>.<device>` that serves the stack `image-builds` per connection with `serve.sh` (its tools pinned by `tools.lock`, its PIN guard), forwarded into the hub host's Lima VM (`portForwards` with `reverse: true`) as one socket owned by the runner's user, mode 0600, in a directory that only that user or root may write.
6. The executor's setting: `BUILD_CREDENTIALS_SOCKET=<that socket's absolute path>` in the runner configuration of the hub host, then a restart of the runner.

- Check (read-only, names only): in the hub host's VM, as the runner's user, `python3 -c 'import socket; s=socket.socket(socket.AF_UNIX); s.connect("<path>"); d=b"".join(iter(lambda: s.recv(65536), b"")); print(sorted(l.split(b"=",1)[0].decode() for l in d.splitlines()))'` prints the four names (and no value); `stat -c '%a %U' <path>` prints `600 <runner user>`.
- Check: the executor announces the scheduling signal `central.builds.socket` (`SELECT features FROM hub.device WHERE id = '<executor id>'` names it next to `central.builds`; the runner checks the socket at every connection and heartbeat).
- Check: a waiting build of an external rule leaves the reason `no_socket_executor` and goes to `judge` (`SELECT state, reason FROM hub.central_build WHERE label = '<label>' ORDER BY n DESC LIMIT 1`), and `judge` reports no `credential_socket_unavailable`.
- Way back: the setting removed and the runner restarted; every step of an external rule is refused again, nothing else changes.
- A value is replaced with `add-secret --replace` and needs no restart: the socket decrypts at each connection.
- A lost or broken YubiKey, as that repository's `secrets/README.md` prescribes for one recipient per device: a new key, new values issued at the registry, at GitHub and a new signing key, the old ones revoked.

## 10. Image builds: the loop at the hub (P4, Q3, part B)

The hub runs the loop of the build rules ([ADR-538 section 4c](../adr/538-a-runner-is-only-hardware.md) points 2 and 3, job `centralbuilds.loop`, `agent_hub.centralbuilds`).
It reads the head of each rule's branch with its read-only App, keeps every state of a build in `hub.central_build` and orders the central executor's steps and the runner device's build.
Release order: the hub first, then the runner devices, then the central executor.

**The switch.**
The hub's feature switch `central_builds` (`src/agent_hub/features.json`, [ADR-538 section 4c](../adr/538-a-runner-is-only-hardware.md) point 12) is the one control of the builds: a pull request changes its line for an environment, and the hub's next release there carries it.
The lines of Staging and Production always change together (`docs/a38.md`, "Feature switches").
No setting on a host turns the builds on or off.

- Before it is switched on in an environment: the records and rules of section 9 and, for external rules, the socket of section 9a are there, and the archive channel below is set up; all of it can be prepared while the switch is off.
- Check: `curl -s https://<hub>/v1/config` names `features.central_builds`.
- Off, the hub orders no new build and reads no branch head; the rules stay stored and listed, and a waiting build stays `waiting`.
  A build that runs at that moment (`judge` to `publish`) is finished: it is placed, built, uploaded and published, and its reports are taken.
- Check that nothing runs any more: `SELECT DISTINCT ON (rule_id) label, state FROM hub.central_build ORDER BY rule_id, n DESC` names only `waiting` and ended states.
- On again, the next pass judges the current head of every rule and starts the waiting builds.
- Way back: the switch off by a pull request; it stops no build that runs.

Built: the hub's loop, its states, the placement, the desired-state fields and the reports; the executor's steps (`agent_runner.central.builds`); the device's build job (`agent_runner.ci.central_build`) with its `ci.job` rows; the archive channel kinds `ci_head` and `ci_image` of the chunked form.
Built as well: the CI area's build without a repository (`agent_runner.ci.central_build.build`, pull request #1461): the device builds from the head archive in its spool in a fresh CI VM of scope `ci` of the rule's fixed task, billed to that task's main session and ended by its organization's credit, which the hub's order names (`org_id`, `wg_id`, `session_id`).
The spools are apart: the central executor keeps the fetched heads and received images in `<home>/central-builds`, the building runner device its heads and images in `<home>/central-device-builds`; the device's job runs on the executor too and clears only its own directory of builds no longer ordered.
The executor reports the address of its archive channel, its setting `ARCHIVE_URL`, in the outbox item `central_channel`.
The seams read the records of section 9: the hub's loop reads only the rules stored in `hub.build_rule`, each signed by the root, and each executor's newest reported channel address (`agent_hub.centralbuilds.seams`); the executor verifies every rule against the platform root and the content check, and opens its `registry_token` and `github_app` records (`agent_runner.central.buildseams`).
So the hub reads the branch heads of the rules the root signed (check 2), and orders a step only of an executor that announces `central.builds` and reported its channel.
Built as well (pull request #1632): the archive channel's transport for the image builds (D-538-6, `agent_runner.central.archive`): the executor serves it on `ARCHIVE_LISTEN` with its own TLS front, the certificate and key of `ARCHIVE_TLS`.
It gives the head archive only to the device of the build's current placement and takes the image archive only from it, by its own desired state; every request is signed by the device's key, every answer by the executor's, and the archives are sealed in parts of at most 1 MiB in order.
The TLS handshake of a connection runs in that connection's own thread within 120 s (`TIMEOUT_S`), so a client that connects and sends nothing never holds up the next one; a connection over the 64 at once is closed without an answer (#1771).
Every runner device announces `ci.central_build` (ADR-1316 P11b).
It fails closed until provisioned: without `ARCHIVE_URL`, `ARCHIVE_LISTEN` and `ARCHIVE_TLS` whose material loads, `agent_runner.central.buildseams.channel_ready` is false, so the executor announces no `central.builds` and the hub orders no step and places no build, whatever the rules say.
Not built: the archives of handed-over sessions (section 4b of ADR-538), which take the same transport later.

**The archive channel** (on the central executor only):

1. A DNS name for the executor's channel (for example `archive.<executor host>`) and a TLS certificate for it from the operator's usual CA (for example Let's Encrypt with DNS validation), as `cert.pem` (the full chain) and `key.pem` in a directory readable only by the runner's account (`chmod 0700`, the files `0600`).
2. The runner configuration of the executor: `ARCHIVE_URL=https://<that name>:<port>`, `ARCHIVE_LISTEN=0.0.0.0:<port>`, `ARCHIVE_TLS=<that directory>`, then a restart of the runner.
3. The port reachable from the runner devices of the platform (the firewall of the executor's host), and from nothing else where the network allows it.
4. A renewed certificate is put into the same directory; the runner reads it at its next start.

- Check: the runner log shows `runner.central archive_listening port=<port>`, and `curl -s https://<that name>:<port>/archive/v1/builds/x/ci_head` from a runner device answers `{"error": "request_invalid"}` over a certificate that verifies.
- Check: the hub holds the executor's channel (`SELECT url FROM hub.central_channel WHERE executor_id = '<executor id>' ORDER BY id DESC LIMIT 1`).
- Check: the executor's announced features name `central.builds` (`SELECT features FROM hub.device WHERE id = '<executor id>'`); the archive channel is the only condition of it.
- A `CENTRAL_BUILDS` left in a runner configuration has no effect: the runner accepts any value, reads none and logs `runner.config_ignored name=CENTRAL_BUILDS reason=decided_by_hub` at its start; it can be removed at any time.
- Way back: the three settings removed and the runner restarted; the executor serves nothing and announces no `central.builds`.

Release order of pull request #1632: the hub first (hub migration `20261218133619_central_build_external`: the columns `digest` and `tag` and their index), then the runner devices (they announce `ci.central_build` and run the external build command), then the central executor.
Its way back: a release without it; the hub's columns stay NULL and unread, and nothing is built while no executor announces `central.builds`.
The central secrets are those of develop: records stored before this release keep working, and nothing has to be stored again.

Checks after the hub release, each read-only:

1. The job runs: the hub's log shows no error of `centralbuilds.loop`, and while the switch is off or no rule is in force it reads no branch head.
   It still reads the rules and their newest builds then; with the switch on it can also refresh what GitHub says of the App's installation.
2. A rule's branch is read: the hub's log shows `centralbuilds.read label=<label> head=<sha> failure=None ...` once per change of the read, and the audit row `central_build.read` carries the label and the head.
   A failed read shows `head=None`, GitHub's code (`failure=`), HTTP status (`status=`), the App account's quota (`remaining=`, `limit=`, `reset=` in UTC) and GitHub's message (`message=`) in the log line, once until it changes.
   The audit row `central_build.read` carries the same without the message, and `hub.central_build_read` keeps all of it.
   The codes: `not_configured` without the hub's read App, `not_found` for a branch the App cannot see or that does not exist, `rate_limited` or `throttled` while the account's quota is spent until `reset`.
3. A build's states: the audit rows `central_build.state` with the build's ID, the rule's label, the state and its reason, one per state, and the log line `centralbuilds.loop rows=<n>` of every pass that wrote some.
4. With the switch off a `waiting` build waits for the switch.
   With it on, a build that waits names why by its newest row: `waiting` (no executor that announced `central.builds`, reported its channel and holds the rule's `registry_token` and `github_app` records), `placing` (no runner device of the platform with `ci.central_build` and room for the rule's cores), `error` with `unreachable`, `lost`, `executor_lost` or `no_owner`.
   `no_owner`: the rule's fixed task is gone or has no main session, so nobody would bear the build's VM.
   `placing` with `refused`: a device refused the build's VM before it existed (ADR-1774 section 1.4); the hub places it on another eligible device and keeps the refusing one out for its refusal hold.
   `error` with `refused`: the fourth placement of the build was refused (each earlier one refused or lost); the hub judges the same head again at its next poll.

Way back of the hub part: the switch `central_builds` off; the tables stay, and the hub orders no new build any more and finishes those that run.
No device changes by it.
A channel tag may still move after the switch went off, until the running builds are finished; from then on it stays on the last image pushed.

## 11. Operations of P4: the protocol and the execution (part 6)

The runner program carries the central executor's part of the operation protocol (`agent_runner.central.operations`) and its execution (`agent_runner.central.execution`, [ADR-538](../adr/538-a-runner-is-only-hardware.md) section 4b point 8) in the reconcile step `central_operations`.
The step acts only while a valid central certificate names the installation and the hub lists `central.api` 3: it then answers the pre-checks, posts and re-delivers results, and ends every operation the hub routed to it with the hand-over.
No type is executed yet: each such operation ends `failed`, once, with its result event and its step in the executor's outbox, `params_lost` (retryable) without kept items of its pre-check, `params_invalid` for a boot key that does not verify or items that do not belong to it, `upstream_error` (retryable) otherwise.

**In production it is inert.**
By the hold of section 2 (confirmed by the orchestrator on 2026-12-19 under the owner's standing rule) the hub host was neither enrolled nor certified until a person had approved the activation of the container mode of the logins there (built by pull request #1860), so no installation acted as a central executor there and the step made no call of the hub and wrote nothing.
The hold ended on 2026-12-21 (§2): from the central certificate of §13.5 on, the step acts on the hub host as this section says.
Nothing in this section is switched on by a setting; there is nothing to do after the release.

- Check (read-only): the log of a certified executor shows `runner.central operation_ended operation=<id> type=<type> code=<code>` once per routed operation, and `operation_waiting … reason=device_unknown` while its platform log does not certify the session's device yet (it resolves with its next reconcile).
- Check: `SELECT count(*) FROM runner.central_ended` in the executor's store counts the operations it ended within the last 30 minutes after the hub stopped listing them; on a runner device of the platform it stays 0 (doctor `hardware_only`).
- Way back: decertify the executor (section 7); the step stops at once, and an operation the hub routed to it waits until the session's device reports it `expired`, as before this part.

## 12. Update with every release

**The release that moves the logins (2027-01-02, ADR-538 §2a).**

1. Before the hub: at least one runner device that takes logins is online with a work image (`agent-runner doctor` shows its work VMs) and with `LOGIN_AUTOMATION=on`.
   With `off` a login with a mailbox falls back to the link at once; a device installed under the exception of 2026-12-16 has `off`.
   Without such a device the tool and the web find no device for a login.
   Remove `LOGIN_SANDBOX=process` from a device with work VMs: its old runner would run the browser on its host until the update.
2. The hub: from its start each new login goes to a runner device, and a login that runs here goes on to its end.
3. The runner devices and this host, by the steps below.
   Until this host is updated its old runner still starts its own logins in containers; the updated one starts none, also not one that waited during the update.
4. Check: §5, "Logins".
   The host keeps its login settings and image until the following pull request is released.

The central executor's runner follows the release like every runner device ([platform-release.md](platform-release.md)): a hub release that expects a higher runner version gives a device below it no work (KONZEPT E-89), and on 2026-12-21 the installation on the hub host stayed on runner version 6 while production expected 7, because nothing updated it.
Its device side is the same script as on the runner devices, `scripts/release/runner_update.py` of the release commit.
On Linux it reads the systemd unit `/etc/systemd/system/agent-runner.service` of §2 instead of a LaunchDaemon (`--unit`) and runs the same phases with these differences:

- `systemctl` stops, starts and reads the unit.
  Every start loads the unit on disk first (`systemctl daemon-reload`, red `bootstrap` when it fails), and a rewrite of the unit whose reload fails puts the former text back.
- The script reads `Environment=` and `ExecStart=` only in the form the runner writes them: every word in double quotes with `\` and `"` escaped by a backslash and `%` doubled, or without quotes and without `"`, `'`, `\` and `%`, and in `ExecStart=` without `$`.
  It refuses any other form before anything changes (`unit_invalid`), because systemd would read it with its own unquoting, escapes and specifiers: keep that form when you edit the unit by hand.
- The store is copied with `cp -a --reflink=auto`; `pg_ctl` is found as the runner finds it (`AGENT_PG_BIN`, the unit's `PATH`, `/usr/lib/postgresql/16/bin`, `/usr/lib/postgresql/15/bin`).
- No image and no work VM: `release.images … state=unchanged`, `workvm=not_installed`.
- The `login` extra stays, without a Chromium on the host.
- Claude Code follows the pin of `images/versions.json` and is installed as root when it is missing or another version (doctor `login_cli version_mismatch`), without npm, which the hub host does not have.
  The script downloads the native package that file pins (`claude_code_native_tarball_url`) and refuses it unless its SHA-256 is the pinned one.
  The program must answer the pinned version, then it replaces `/usr/local/bin/claude` in one step: that is the first directory of the unit's `PATH`, so the daemon finds it first.
  Every red before that step keeps the program that was there: `claude_download`, `claude_digest`, `claude_archive`, `claude_pin_unreadable`, and `claude_install` after a line `release.host claude_install_output …`.
  `claude_install` after a line `release.host claude_found=<path|none> version=<version|none> wanted=<pin>` comes after it: the new program is in place, but the unit's `PATH` finds another one first (platform-release.md, the table of red lines).
- The second agent program's login program follows the `linux-arm64` build of `scripts/macos-package/lock.json`, the golden's musl tarball of `images/versions.json` (a test keeps both equal).
  It is downloaded as root, checked against its SHA-256 and installed at `/Library/Application Support/DFXAgentRunner/host/bin/codex`, the runner's fixed login command (`release.host … program=installed_<version>`, then `current`).
  With it there the runner announces `login.program`, so `agent-platform program login --org` reaches this executor; a release without that build reports `program=not_pinned`.
- A switch first checks the login container image the release will run with: its label `agent.login.playwright` must be the Playwright version of the release's `login` extra and its label `agent.login.screen` must be `window`, else `release.red … reason=login_image_stale exit=1` and nothing changed.
  The line before it names both versions, or `login_image_screen=<label|none> wanted=window`; without an image there is nothing to check.
- A release that changes that Playwright version, or whose host holds an image without the label `agent.login.screen=window` (every image built before 2026-12-24), names the image built for it with the setting `LOGIN_CONTAINER_IMAGE=sha256:<64 hex>` of the release command (`--set`).
  The switch writes it into the unit's `AGENT_RUNNER_LOGIN_CONTAINER_IMAGE` only after the old daemon stopped and before the new one starts (`release.switch login_image_set=<new> former=<old|none>`).
  Only that assignment changes, also on an `Environment=` line shared with other variables.
  Its way back puts the former image back (`login_image_back=…`): neither release ever runs with an image of another version, which its doctor would refuse (`login_container` fail `image_version`).
  Never put a new image into the unit by hand before the release: the old daemon (`Restart=always`) and the preflight's doctor would refuse it.

**The release command.**
It lives in the operator's infrastructure repository (platform-release.md §1).
The hub host is one more entry of its device list, reached over SSH as an administrator with `sudo` without a password like a runner device (platform-release.md §2.1), and is updated in the phase `runners` with the runner devices.
A release that raises the hub's minimum runner version releases it before the hub, as every runner device (platform-release.md §1.2).
Until that entry exists, an operator runs the steps below by hand with every release whose plan switches the runner (`release.plan runner=switch`), right after the runner devices.

**By hand, on the hub host** (an administrator's shell; `<commit>` is the release commit, 40 hex):

1. Only when the release changes the `login` extra's Playwright version, or the image the unit names lacks the label `agent.login.screen=window` (every image built before 2026-12-24): build the image of the release (§2, "The image") as the service account in a checkout of `<commit>`, in its rootless engine.
   Without it, step 2 ends with `reason=login_image_stale` after the line `release.switch login_image=<label> wanted=<version>` or `release.switch login_image_screen=<label|none> wanted=window`, and nothing changed.
   Take the image's ID (`docker image inspect --format '{{.Id}}' <image>`, `sha256:<64 hex>`).
   Leave the unit as it is: step 2 writes the ID into it at the right moment.
   Do the same once for an image without the label `agent.login.vnc=x11vnc` (built before 2026-12-27) when the screen of a waiting login shall be offered; no release refuses such an image.
2. The update itself, the script of the release commit piped to Python as root as the release command does (never a file in a directory another account can write):

   ```sh
   curl -fsSL "https://raw.githubusercontent.com/DFXswiss/agent/<commit>/scripts/release/runner_update.py" \
     | sudo -n python3 - all --commit <commit>
   ```

   With the image of step 1, add `--set LOGIN_CONTAINER_IMAGE=<image ID>` to the second line.

   The first run switches the installation over to the release layout by itself (`release.adopt … state=switched_over`: the unit's `ExecStart=` then starts `<base>/current/.venv/bin/python`, with a `systemctl daemon-reload` and without a restart; base: `agent-release` beside the runner home), as on a runner device (platform-release.md §2.1).
   `adopt` refuses an installation that does not run from a clean checkout (`adopt_source`, `adopt_dirty`) and changes nothing: then install the runner of `<commit>` from a clean checkout as in §2 and run step 2 again.
3. Green is `release.green phase=all`; the exit codes are those of platform-release.md §2 (1: nothing changed, 2: the previous release runs again, 3: look at the host, 4: the new runner runs and a host part failed); the log is `/var/log/agent-runner-release.log`.

- Check: the hub host's doctor of §13.4 (the unit's environment and interpreter, `<base>/current`) shows no `fail`, `os` ok `linux-container` and `login_container` ok `ready`.
- Check (read-only, the hub's owner connection): `SELECT runner_version FROM hub.device WHERE id = '<executor id>'` names the release's runner version, the one the hub expects (`agent_hub.device.runner_version`).
- Check: the platform's device list shows no central executor (pull request #1945): a runner of a release with #1945 announces `host.central_executor`, and such a device - or one a central certificate names - is in no list and no total there.
- Way back by hand: platform-release.md §2.3, with `sudo systemctl restart agent-runner.service` instead of `launchctl kickstart`.
  When the switch named a new login image (the line `release.switch login_image_set=<new> former=<old|none>` in `/var/log/agent-runner-release.log`), first put the former image ID of that line back into the unit, and for `none` remove the assignment.
  Do it with `sudo systemctl edit --full agent-runner.service` (`AGENT_RUNNER_LOGIN_CONTAINER_IMAGE`), then `sudo systemctl daemon-reload`, then restart.
  The way back is green only once `agent-runner doctor` shows `login_container` ok `ready` as well.
  The script's own way back (exit 2) does this by itself (`login_image_back=…`).

## 13. Activation in production: every subscription on the hub host (2026-12-21)

**Changed on 2027-01-02** (ADR-538 §2a): the measurement and the renewal stay on the hub host, and the logins do not run there.
A runner device that serves an organization's login holds that organization's key, so the key rule of gate 3 and the rotation of step 13.7 that takes the key from every runner device wait until a login can be stored without it.

**The order.**
The owner decided on 2026-12-21 that every subscription, of persons and of organizations, is measured and renewed by the central executor on the hub host only, and that no runner device holds an organization's key, measures or renews (ADR-538, rule E-78, ADR-1892 §6 as amended).
The owner's words (about 20:45 UTC, verbatim): "ich will jetzt die richtige lösung wo die abos auf dem hub gemanaged werden, nichts anderess".
They are the approval of the container mode of the logins on the hub host (§2), and they exclude every interim: no transfer back to a person and no runner device with an organization's key, also while the 77 subscriptions of the organization DFX are not measured.

**Who does what.**
- **Operator** (the orchestrator, which holds the platform root key): every step on the hub host as an administrator and through the hub's read-only owner connection.
  The root-key steps (the central certificate and, if needed, the platform access of DFX) run on the operator's machine where the key lies, never on the hub host ([platform-root-key.md](platform-root-key.md)).
- **Owner**: no further step but gate 4; the order above is the approval of the activation and of the root-key steps.
- **An admin of DFX** (the owner or any other admin, with the admin's own `agent-platform`): the rotation of DFX's key, step 13.7, because only an admin holds and wraps it.

**Why the 77 come back without a new login.**
Since the transfer (19:54-20:02 UTC) no device holds DFX's current key and is elected, so nobody measures or renews them; the access tokens run out one by one, the refresh tokens stay valid.
Once the executor holds DFX's key and is elected, its first round renews every such subscription from its refresh token and measures it again.
Only a subscription whose refresh token the provider refuses then needs a new login ([subscription-relogin.md](subscription-relogin.md)); since 2027-01-02 that login runs in a work VM of a runner device.

### 13.1 Gates

1. **Before step 13.5 - V20** of the hub-call inventory is repaired and confirmed on GitHub's runners (§11).
   The executor calls those routes on every reconcile.
2. **Before step 13.5 - the hub host's runner is at the current production release and in container mode.**
   The check of step 13.4 is green: the hub host's doctor (13.4) shows no `fail`, `os` ok `linux-container` and `login_container` ok `ready`.
   `hub.device.runner_version` of the host is the version the hub expects.
3. **Before step 13.7 - the code of the order is in production** (hub, runners and the admin's `agent-platform`), in three parts:
   - the election: only central executors for an organization's subscriptions, and once an executor measures no device but a central executor for any owner, platform runner device or device of an organization (`agent_hub.usage.polling`, `agent_hub.credentials.renewal`);
   - the key rule: among devices only central executors read an organization's key (rule W2 of an organization's `cred` scope; hub, runner and web core);
   - the release rule: an organization's subscription is released to a session whose model requests go through the relay of a central executor that holds the key, not only to a session whose own device holds it (`eligible_owners` of `agent_hub.credentials.eligibility`, read by `agent_hub.models.access` and `agent_hub.subscriptions.store`).
   Without the third part no DFX session gets one of the 77 subscriptions after the rotation, relay or not.
   There is no exception for the key rule: the executor joins DFX only with DFX's platform access (ADR-471).
   With that access every platform runner device joins DFX by itself as well, so under today's rule the rotation would always wrap DFX's key for them.
   Steps 13.2 to 13.6 do not wait for this gate.
4. **Before step 13.7 - the owner's decision on DFX's company GitHub records.**
   The rotation seals them under the new epoch as well, so no runner device opens them any more.
   A runner of this release announces no `central.operations`, and the executor executes no operation type yet (§11, ADR-538 section 4b point 8).
   So after the rotation every GitHub operation of a DFX session that acts with a company identity fails until that is built.
   The operator reports this to the owner with the count of DFX's company identities (`agent-platform github accounts` of an admin of DFX), and step 13.7 runs only on the owner's decision to accept it.

### 13.2 Read DFX's state (operator, read-only, before and after each step)

```sql
-- platform access of DFX (the executor joins only an organization with platform access, ADR-471)
SELECT platform_access FROM hub.org WHERE id = '<DFX>';
-- the devices assigned to a workgroup of DFX now (every one is a reader of DFX's key until the key rule is released)
SELECT DISTINCT d.device_id, dv.kind FROM hub.wg_device d JOIN hub.wg w ON w.id = d.wg_id
  JOIN hub.device dv ON dv.id = d.device_id WHERE w.org_id = '<DFX>' AND d.unassigned_seq IS NULL;
-- the holders of DFX's current key
SELECT k.recipient_id, dv.kind FROM hub.key_wrap k LEFT JOIN hub.device dv ON dv.id = k.recipient_id
  WHERE k.scope = 'cred' AND k.scope_id = '<DFX>'
  AND k.epoch = (SELECT max(epoch) FROM hub.scope_epoch WHERE scope = 'cred' AND scope_id = '<DFX>');
```

### 13.3 DEV and STG first

Run steps 13.4 to 13.9 on the hub host of DEV, then of STG, with a test organization that owns one subscription transferred to it (`agent-platform subscriptions transfer`).
Let its access token run out before step 13.7: the check of 13.9 must show the renewal from the refresh token.
Production follows as soon as DEV and STG are green; it waits for nothing else but the gates of 13.1.

### 13.4 Install (operator, hub host)

§2 "The hub host's settings": the service account, its rootless Docker engine with the delegated cgroup controllers, the login image of the release's Playwright version.
Then `agent-runner service install --user <account> --profile platform` with `LOGIN_SANDBOX=container` and `LOGIN_CONTAINER_IMAGE`.
**Production as found on 2026-12-21** (the operator's read): the hub host already runs `agent-runner.service` under the account `agentrun`.
It is the platform device `01a29803-a493-7e70-9b24-4d669a6228a8`, certified and online, on runner version 6.
Its rootless Docker engine runs (`uidmap`, `dbus-user-session` and `docker-ce-rootless-extras` installed, `/etc/subuid` and `/etc/subgid` set, linger on).
So it was enrolled and certified while the hold of §2 stood; the hold's reason was that such a device is an ordinary platform device that may receive sessions (§3).
The runner admits a Linux host only with `LOGIN_SANDBOX=container` and answers every other Linux setting `unsupported_os` (§2), and on Linux it has no Lima, so it cannot have run a VM.
The operator confirms that no session, work, test or CI VM was ever placed on `01a29803-a493-7e70-9b24-4d669a6228a8` (its rows in the hub's placement and the platform's device list) and reports any finding before step 13.5.
A daemon that runs and is online on Linux runs with `AGENT_RUNNER_LOGIN_SANDBOX=container` in its unit already: the runner refuses Linux without it at its start (`agent_runner.config`).
`agent-runner doctor` reads the settings from the environment of the shell that calls it, not from the unit, so from a plain shell of `agentrun` it fails `os` `unsupported` whatever the unit says.
The unit does not start an `agent-runner` program either: it starts its interpreter with `-m agent_runner run` (after the adopt of §12 `<base>/current/.venv/bin/python`).
Every `agent-runner` command checks the platform when it loads its settings, so from a plain shell on Linux each one refuses with `unsupported_os`.
**The hub host's doctor**: every `agent-runner` command on the hub host (or another Linux host of a central executor) in this runbook - §2 to §5, §12 and §13, the doctor and the `enroll --platform` of DEV and STG alike - runs with the unit's environment and the unit's own interpreter, `sudo -u agentrun env $ENV "$PY" -m agent_runner <command>`.
The exception are `agent-runner service install` and `service uninstall`: they run as root, the install before a unit exists.
Both take the settings from root's environment, at least `AGENT_RUNNER_LOGIN_SANDBOX=container` and `AGENT_RUNNER_LOGIN_CONTAINER_IMAGE=<image ID>` (the install also the rest of §2), because every command first checks the platform.
For example `sudo env AGENT_RUNNER_LOGIN_SANDBOX=container AGENT_RUNNER_LOGIN_CONTAINER_IMAGE=<image ID> … agent-runner service install --user agentrun --profile platform`, and the same two settings before `agent-runner service uninstall`.
For the doctor:

```sh
systemctl show agent-runner.service -p Environment --value      # the unit's settings
ENV=$(systemctl show agent-runner.service -p Environment --value)
PY=$(systemctl show agent-runner.service -p ExecStart --value | sed -n 's/.*path=\([^ ;]*\).*/\1/p')
sudo -u agentrun env $ENV "$PY" -m agent_runner doctor
```

Missing (what that read shows; as found, at least the cgroup drop-in and the login image), done in this step in this order:

1. As root: the drop-in `Delegate=cpu cpuset io memory pids` for `user@.service` (for example `/etc/systemd/system/user@.service.d/delegate.conf`), then `systemctl daemon-reload`.
   Then a new login session of `agentrun` (or `systemctl restart user@<uid>.service`), so its user manager takes the controllers.
   Check: `cat /sys/fs/cgroup/user.slice/user-<uid>.slice/user@<uid>.service/cgroup.controllers` names `cpu memory pids`.
2. As `agentrun`: the login image of the release's Playwright version in its rootless engine (§2 "The image"); its ID is `LOGIN_CONTAINER_IMAGE`.
3. The runner of the current release with that image in the unit: §12 by hand, `runner_update.py … all --commit <commit> --set LOGIN_CONTAINER_IMAGE=<image ID>` (Linux support of the script: #1946), which writes `AGENT_RUNNER_LOGIN_CONTAINER_IMAGE` into the unit.
   Only if the read above shows no `AGENT_RUNNER_LOGIN_SANDBOX=container`: add it with `sudo systemctl edit --full agent-runner.service` in the quoting §12 names for `Environment=`, then `sudo systemctl daemon-reload` and a restart.

Check: the hub host's doctor (above) shows no `fail`, `os` ok `linux-container` and `login_container` ok `ready`.

### 13.5 Name it (owner's root key, run by the operator)

The device is enrolled and certified already, so no invitation and no new certification: only the central certificate, at once after step 13.4 is green.
Run it on the operator's machine where the root key lies, never on the hub host ([platform-root-key.md](platform-root-key.md)); the same holds for step 13.6.

```sh
agent-hub platform central --key-file <root key file> --hub https://<hub> --device 01a29803-a493-7e70-9b24-4d669a6228a8
```

It prints `central certificate of 01a29803-a493-7e70-9b24-4d669a6228a8 at seq <n> stored`.
Check (read-only): `SELECT device_id, seq FROM hub.central_certificate WHERE device_id = '01a29803-a493-7e70-9b24-4d669a6228a8'` names the row; whether it is valid shows in the checks below (`central.functions`).
The owner's order of 2026-12-21 is the approval of this step; the orchestrator holds the root key and runs it as the operator.
With `LOGIN_SANDBOX=container` the host runs no VM and reports no VM capacity (§2), so it takes no session before or after the certificate.
Check: the hub host's doctor (13.4) shows `hub` ok and `hardware_only` ok `central_executor`; the log shows `runner.platform_key`; `GET /v1/device/state` of any runner device names `measurement` and `requests` in `central.functions`.
On DEV and STG, where no executor is enrolled yet, the invitation, the enrolment and `agent-hub platform certify-pending --device <id>` of §3 come first.
The enrolment runs as 13.4 says for every `agent-runner` command there: `sudo -u agentrun env $ENV "$PY" -m agent_runner enroll --platform --hub https://<hub> --code <code>`.

### 13.6 DFX's workgroups (operator with the root key, only if needed)

If `platform_access` of 13.2 is false: `agent-hub platform grant-org-access --key-file <key> --hub https://<hub> --org <DFX>`.
The executor then joins DFX by itself (ADR-471); check with the second read of 13.2 that it is listed.

### 13.7 DFX's key to the executor (an admin of DFX)

Only after gates 3 and 4: `agent-platform subscriptions org-rotate --org <DFX>`.
It draws a new epoch of DFX's key and wraps it for the readers of the released rule: the admins, their agents and the executor, no runner device.
It seals every record of DFX under it in one request, the company GitHub records included (gate 4).
Check: the third read of 13.2 lists the executor and no other device.
A refusal `author_not_writer` names a record written by a device that is no reader: ADR-1892 §2 gives its remedy.

### 13.8 Model access of sessions (operator)

The sessions of DFX use its subscriptions through the executor's model relay, since no runner device holds DFX's key any more; the release rule of gate 3 lets the hub give such a session the subscription.
Measurement and renewal do not wait for this step.

**This step switches the relay on for every session of the platform, not only for DFX.**
Once a valid executor announces `central.relay`, the hub names the function `relay` and lists every live session on every platform device to it (`agent_hub.central.relay`).
Every such session with a boot key then takes the relay form at its next start or renewal of its provisioning, and a start without a grant fails `model_access_unavailable` (ADR-538 section 3a, "Rollout").
An order of the kind `file` (a token file on a device, which only a hub from before 2026-12-27 gives) is refused `missing` at the relay; the operator's pool serves from further subscriptions ([operator-subscriptions.md](operator-subscriptions.md)).
With the platform key and the management key imported, the hub also names `secrets`, and from then on the runner devices stop issuing DFX keys and measuring the spend ([model-access.md §1a](model-access.md#1a-the-operators-secrets-at-the-central-executor-adr-538-step-p3)).

1. On the operator's machine with the root key: import the operator's secrets, the platform key and the management key ([model-access.md §1a](model-access.md#1a-the-operators-secrets-at-the-central-executor-adr-538-step-p3)).
   Shared subscriptions are no secrets to import: they are further subscriptions with the use of the pool ([operator-subscriptions.md §1](operator-subscriptions.md)).
   Each command must print `stored` for the executor.
2. On the hub host: the TLS front for the relay's address and the settings `AGENT_RUNNER_RELAY_URL=https://<name>/relay/v1` and `AGENT_RUNNER_RELAY_LISTEN=<host:port>` behind it (both or neither, [05-runner.md §10.2a](../spec/05-runner.md), ADR-538 section 3a), in the unit as §12 says for `Environment=`, then `systemctl daemon-reload` and a restart.
3. Check: `central.functions` of `GET /v1/device/state` names `relay` and `secrets`; the hub holds a grant for new sessions (`SELECT count(*) FROM hub.relay_grant WHERE created_at > now() - interval '10 minutes'`); a new session of any organization answers its first model request; and 13.9's session check for DFX passes.
4. Way back: remove both settings and restart; the hub names no `relay` any more, and every relayed session is provisioned directly again at its next renewal (ADR-538 section 3a, "Rollout").
   DFX's sessions then have no access to the 77 subscriptions until the relay returns, because no runner device holds DFX's key.
   The runner stops announcing `central.secrets` as well, so the DFX key issuing and the spend measurement return to the runner devices.

Test runs with model access ([ADR-2970](../adr/2970-a-test-run-gets-model-access-through-a-grant-of-its-own.md)) use the same relay and need no setting of their own: once this step is done and the hub places the test runs, a `test.run` may name `model`.
Before that such a run ends with a sentence that says what is missing.
Before you take this step, check with a real stream of every provider the relay will serve (`POST /v1/messages` with `"stream": true`) that it names `input_tokens` and `output_tokens` in its `usage` and ends with the event `message_stop`.
An answer without them counts as unknown and uses up the whole limit of its run; sessions have no such limit.
Do not take this step for a test run alone: it changes the model access of every session, as said above.

### 13.9 Verify

- §5, every row.
- `agent-platform subscriptions summary` (or "My subscriptions" of an admin of DFX): the 77 subscriptions are no longer "not verifiable" and each has a reading younger than 30 minutes within one hour of step 13.7.
- The executor's log shows a renewal of every subscription whose access token had run out (`runner.renewal` lines) and no subscription moved to "waiting for login" except those whose refresh token the provider refused.
- No runner device's log shows `runner.quota reported` or a renewal for any owner, and `quota_poll_owners` of every device that is not a central executor is empty.
- A new session of DFX runs on one of the 77 subscriptions through the relay (its access order names the subscription, and the executor's relay reports its requests).
- A GitHub operation of a DFX session with a company identity fails as gate 4 says, until the executor executes operations; nothing else of DFX's GitHub work changes.

### 13.10 Way back

§7 (decertify), with its sentence on the election of before replaced as §7 now says.
By the owner's order nothing replaces the executor: while it is decertified or offline nobody measures or renews, and no runner device takes the duty back (ADR-092 §2).

### 13.11 Not done by this activation: the keys of persons

The credential key `CK` of every person who consented in an organization with platform access is sealed for the platform key (ADR-470), and every platform runner device holds the platform key until ADR-538 P5 (the central platform key) and P6 (the strip of the runner devices).
So after this activation runner devices no longer measure or renew persons' subscriptions, but they still can open them.
Neither P5 nor P6 is built; the owner's order "no runner device holds the keys" is fulfilled for persons only with them, and this open point is reported to the owner as such, not accepted as an interim.
