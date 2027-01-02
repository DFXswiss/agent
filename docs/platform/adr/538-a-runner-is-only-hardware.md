# ADR-538: A runner device is only hardware – every credential function runs centrally

Status: Accepted (2026-12-03; rule E-62 of the owner).
Amended by [ADR-2970](2970-a-test-run-gets-model-access-through-a-grant-of-its-own.md) (2026-12-26): section 3a - a placed test run gets a grant of its own.
Supersedes in part ADR-007, ADR-010, ADR-011, ADR-015, ADR-072 §8,
ADR-051, ADR-052, ADR-053, ADR-065, ADR-070, ADR-077, ADR-079 (c), ADR-074, ADR-075, ADR-078 (§7 and the holder of identity records), ADR-081 §7, ADR-084, ADR-352, ADR-386 §3, ADR-497, ADR-504 §6, ADR-090 §2 and §4, ADR-092, ADR-099,
ADR-098 (`subscription_login`, §3, §4 and §7), ADR-038 (the initial prompt, the final text and the forwarded reads), ADR-012 (the runner's formal checks), ADR-059, ADR-076 §3, ADR-080 §1 and §3, ADR-085 §4 and §6, ADR-088, ADR-089 (§2, §5 and the consequences), ADR-094 §4, ADR-097, ADR-109 §5, ADR-544 ("Files into the window"), ADR-351 (§5 and the consequences), ADR-390, ADR-552,
ADR-631 (§7 with addendum item 5, §8), ADR-640 §4.1, ADR-101, ADR-655 §3 and §4, ADR-100, ADR-106, ADR-110 §1, ADR-320 §4, ADR-325 §6a, ADR-344, ADR-387, ADR-370, ADR-418, ADR-478, ADR-650 §2, ADR-681, ADR-691, ADR-465 (the `login` part of the platform profile), ADR-470 §2 and §3 (who holds the platform key) and ADR-471 (who
receives the organization keys); section 10 lists each part.
Amended by [ADR-818](818-the-hub-chooses-the-subscription-of-a-session.md) (2026-12-08, rule E-73): §3 - the hub decides which access a session runs on; the central model relay executes that order instead of picking.
Amended 2026-12-09 (pull request #869, order of the task
owner): the registry token of the CI controller's image builds is a recorded exception until package P4 (section 6,
"Registry token of the CI controller").
**That exception is withdrawn by rule E-78 of the owner (2026-12-11,
[KONZEPT](../KONZEPT.md#e-78)): runner devices are plain, interchangeable VM hosts without exception; no registry token is
set up on a device.**
By the same rule the CI controller itself leaves the runner devices with package P4 and runs
centrally: wherever section 2 or P4 leaves "the pool device's controller" on a device, that part is superseded, and a
device only runs the CI VMs the hub orders, like any other VM.
A table of P4 that would keep data only on a device
reaches the hub as ciphertext.
Amended by [ADR-820](820-a-device-decides-nothing.md) (2026-12-08, rule E-76): §1 - a runner device also decides nothing a central party can decide; §4a - the checks on content that move into the session's guest apply the rule and the limits the hub sends and have none of their own;
§6 - what a runner keeps after the strip is limited to the physical necessities of ADR-820 §3 (the timing of the branch keeper's round moves to the hub as well).
Amended 2026-12-12 (decision D-538-2 of the owner): the central executor runs on a host of its own - neither the hub host nor any runner device - that runs the login VMs of section 2; the machine was not named then (sections 1, 8 and 9).
The two further questions of the former D-538-2 stay open as D-538-4 and D-538-5 (section 9).
Amended 2026-12-16 (decision of the owner, changes D-538-2 of 2026-12-12): the central executor runs on the hub host, never on a runner device (sections 1, 7, 8 and 9, Consequences).
The owner's words: "nein, zentrale stelle ist [the hub host], niemals ein runner" and "auf [the hub host] löuft der agent api, das ist der hub, das ist die zentrale".
Section 8 states the changed threat model; D-538-4 and D-538-5 stay open.
Amended 2026-12-12 (pull request #1030, step P3 part 2): section 3a fixes the relay protocol - the boot key reported to
the hub, the session grant issued by the central executor and sealed to the guest's boot key, the relay form of the
gateway's provisioning, the relay's checks and reports - and the interface of provider families and wires through
which ADR-1027 adds further families without changing the relay.
Amended 2026-12-14 (owner decision 14.12.2026, pull request #1069, [ADR-1027](1027-agent-programs-provider-families-and-access-kinds.md) section "Amendment (2026-12-14, pull request #1069)"): §3 - the credentials of the family `openai` are owner records under `CK` like the first program's and take its dual path (the relay while one is online, §3a; the direct provisioning otherwise);
the family `google` stays relay only.
Amended 2026-12-14 (owner decision 14.12.2026, rule E-83, pull request #1137, [ADR-1137](1137-the-hub-keeps-the-pull-requests-of-the-core-repositories.md)): the read of the pull requests of the core repositories is no function of the central executor; the hub runs it itself with a read-only GitHub App whose key lies in the hub's service environment;
no runner device holds or reads anything for it.
Amended by [ADR-1085](1085-vm-sizes-are-cpu-packages.md) (2026-12-14, rule E-84): where this decision bounds a declared work VM size by the device's setting, that setting is `WORKVM_MAX_CPUS`, the number of cores, instead of `WORKVM_MAX_SIZE`.
Amended by [ADR-1452](1452-all-work-symmetric-across-eligible-runners.md) (2026-12-16, rule E-71 as changed): §4c point 4 - a central build goes to the eligible device with the smallest occupancy once it takes the build, then the lowest load, then in turn.
Amended by [ADR-1316](1316-hub-work-runs-only-on-the-hub.md) (2026-12-15, rule E-88): §1 - a runner device takes orders only to run CI jobs, sessions and VMs; §6 - the branch keeper's round, which §6 keeps on the runner, moves to the hub, and so does every other coordination job.
Amended 2026-12-15 (pull request #1320, step P4 part 0): section 4b fixes the protocol of the operations that run centrally - the hand-over per session, the items sealed between the guest and the central executors, the results and the pre-checks, and what of the outcome reads and the branch keeper is left to the central executor; the transport of large archives is D-538-6 (section 9).
The same amendment narrows "sealed to the central executor" of section 1 for the content of one operation, which is never stored at the hub: before P5 it is sealed only to the one executor the hub names, which alone keeps it (section 4b point 2).
Amended 2026-12-18 (pull request #1632): the archive channel's transport of D-538-6 is built for the image builds of section 4c (section 4c point 10), and section 4c gets a second kind of build rule, the external image rule (section 4c point 11).
Its credentials come only from the secrets socket of the executor's own device (DFX's per-device age and YubiKey mechanism), never from a central secret.
Amended 2026-12-15 (pull request #1320): D-538-6 is decided - large archives travel directly between the session's runner and the central executor (section 4b point 3, section 9); the GitHub reads of Q2, the CI controller's loop (Q3), `rules.set` of the level `personal` (Q4) and the Telegram bridge (Q5, variant A) are part of P4 (section 2, section 7 step 5).
These decisions, variant A of Q5 among them, were taken by the orchestrator on 2026-12-15 (22:15 CET) under the owner's mandate of 2026-12-15 (finish every open pull request, decide alone), not by the owner, and the owner may reverse them.
Amended 2026-12-15 (pull request #1320, rule E-88): the outcome reads and the branch keeper leave the central executor's part of P4 for the hub of [ADR-1316](1316-hub-work-runs-only-on-the-hub.md) (section 4b points 6 and 7).
Amended 2026-12-16 (pull request #1396, question Q3 of step P4): section 4c designs the image builds of the CI controller's loop - the loop and the build VM at the hub (rule E-88), every call with a credential at the central executor on the hub's order, and the archives over the archive channel of section 4b point 3.
The registry token and the App key are central records there, the build rules are signed by the root, and section 8 names the residual risks.
Amended 2026-12-16 (exception of the owner to rule [E-78](../KONZEPT.md#e-78), approved with the words "do it! jetzt umsetzen!"): new runner devices of the platform are added before P6, with no operator secret file or setting and with `LOGIN_AUTOMATION=off`, and P6 strips them like every other runner device (sections 6 and 7).
Amended 2026-12-16 (pull request #1448, the login sandbox on the hub host): the owner's words of that day doubt that a login needs a VM of its own and, if one is needed, place it in a separate Lima VM next to the hub host (sections 2 and 9).
The container per login (a proposal of pull request #1448) and the hold of the hub host's certification until that container mode is built (a decision of pull request #1448 in reply to a review finding) are both confirmed by the orchestrator on 2026-12-19 under the owner's standing rule (sections 1, 2, 7 and 8).
Amended 2026-12-19 (pull request #1846, step P4 part 6): the two proposals of pull request #1448 are confirmed by the orchestrator on 2026-12-19 under the owner's standing rule of that day that the agents choose the professional option on technical questions themselves and bring only business decisions (money, production, irreversible steps) to the owner.
They are: (1) on the hub host each subscription login runs in its own container (not built when confirmed; pull request #1860 has since built it as an opt-in setting); (2) the hub host is neither enrolled nor certified until that container mode is built, and since pull request #1860 until a person has approved its activation on the hub host.
The owner may reverse both.
Where the key of [ADR-1252](1252-dfx-debug-with-the-platforms-own-hardware-key.md) is plugged in stays open: its hardware placement on the production Mac is the operator's.
Amended 2026-12-21 (owner, pull request #1962): the owner approved the activation on the hub host with the words (verbatim) "ich will jetzt die richtige lösung wo die abos auf dem hub gemanaged werden, nichts anderess"; this is the person's approval of the container mode that decision (2) waits for, and it ends the hold (central-executor.md section 13 orders the activation).
The same words decide for the subscriptions, without an interim.
Once a central executor takes the measurement, no device but a central executor - platform runner device or device of an organization - is elected to measure or renew any owner's subscriptions.
That holds also for an owner no central executor is eligible for and also after the last executor was decertified: the fallback of section 7 step P2 ("an owner no central executor is eligible for, and every owner without a central executor, keeps the election of before") ends in both its cases once a central executor took the measurement.
An organization's subscriptions are measured and renewed by a central executor only, and its credential key is read among devices only by central executors ([ADR-1892](1892-subscriptions-owned-by-an-organization.md) section 6 as amended).
This narrows the exception of section 6 and D-538-1 for every subscription.
The `CK` of persons sealed for the platform key stays on the runner devices until P5 and P6, which remain the steps that remove it; they are not built, and this is an open point of the owner's order, not an accepted interim (central-executor.md section 13.11).
The same pull request #1846 builds the execution part of the central executor (section 4b point 8) and registers its reconcile step, which acts only while a valid central certificate names the installation; by decision (2) no executor was certified in production, so the step made no call there; that hold ended on 2026-12-21 (amendment above, central-executor.md section 13).
Amended by [ADR-820](820-a-device-decides-nothing.md) (2026-12-21, rule E-76, work package WP-00): the largest work VM (`WORKVM_MAX_SIZE`, `WORKVM_MAX_CPUS`) is the hub's `workvm.max_size` and operator root in the guests (`GUEST_OPERATOR_ROOT`) the hub's `guest_operator_root`, sent in the device state's `decisions`.
Sharpened by [ADR-2020](2020-a-runner-device-runs-only-a-minimal-vm-launcher-on-macos.md) (2026-12-22, rule [E-96](../KONZEPT.md#e-96)): after the strip a runner device keeps on macOS the launcher of ADR-2020 section 3 and nothing else; section 6 is read that way, and every function it leaves on the device runs inside a Lima VM.
Amended 2026-12-27 (pull request #3401): a token file on a device is no subscription and no access any more, before the strip of P6 and on every device.
An entry that counts as a subscription always has a mail address, of every kind and from every source; a token file holds only a token and can have none.
A further subscription of the operator with `use: pool` replaces it and serves as before, released by `org_operator_subscriptions` of the platform log alone (sections 2, 5, 6, 7 and 10).
Section 5a says what the hub, the runner and the stored data do with the token files that are left.
Amended by [ADR-3765](3765-the-platform-decides-who-reaches-a-repository.md) (2026-12-28): before a GitHub operation is handed over and before a GitHub token is minted for it, the hub decides that every repository it names is assigned to the task's workgroup; the central executor gets a token for exactly those repositories, and it decides nothing about them itself.
Until the central executor runs the sessions' GitHub operations (P4 to P6), devices that hold the App's key go on minting tokens themselves after the hub's answer; the package RA-12 ends that, and RA-11 narrows the token of the controller of checks to the repository of its job.
Amended 2026-12-28 (pull request #4027): the hub's feature switch `central_builds` is the one control of the image builds of section 4c, and the central executor's own setting for them is retired (section 4c points 9 and 12).
Amended 2026-12-29 (pull request #4141): with that switch off the hub orders no new build and finishes every build that runs (section 4c point 12).
Amended 2026-12-29 (pull request #4253): the renewals of further ChatGPT logins are handed over exactly like those of Claude ones, to an executor that announced `central.program_renewal` (section 7 step P2).
Amended 2026-12-29 (pull request #4294): a handed renewal names its generation, the login it belongs to, and the row at the hub keeps its subscription kind (section 7 step P2).
Amended 2027-01-02 (owner decision, rule [E-110](../KONZEPT.md#e-110), pull request #5756): a subscription login runs in an ordinary work VM of a runner device, never on the hub host; section 2a holds the decision and goes before every sentence below that places a login or its browser at the central executor, in a login VM of its host or in a container on the hub host.

- [KONZEPT](../KONZEPT.md): [E-62](../KONZEPT.md#e-62), [E-50](../KONZEPT.md#e-50), [E-31](../KONZEPT.md#e-31), [§5](../KONZEPT.md#k-5), [§3 Punkt 8](../KONZEPT.md#k-3-b8)
- Deviates from DESIGN.md: no
- Summary: A runner device only provides Lima VMs: it authenticates as a device, takes orders, runs VMs from the golden, reports capacity, health and metrics and carries data between the platform and its VMs.
  Every function that holds, opens, renews, measures or logs in a credential - Claude subscriptions (also the operator's), mailboxes, GitHub, the model-access keys, `dfx.debug` - moves to the central executor, a principal of the platform that runs on a host the platform operates and never on a runner device.
  Model requests of a session leave its VM through the central model relay, which injects the provider credential, so no provider credential reaches a runner device or a VM.
  The rollout makes the central path live first and strips the runner devices of the platform last; running tasks keep their model access at every step.
  Devices of an organization follow with open decision D-538-1.

The owner, 2026-12-03: "DFX-Abos haben nichts auf dem runner verloren. ein runner ist nur eine hardware welche lima vm
laufen lässt die von agent bestellt werden. […] alles andere muss zentral von agent gemanaged werden, niemals auf dem
runner" – "diese regel muss vollständig durchgesetzt werden auch auf bestehender hardware".
(Numbered after its pull
request, `adr/README.md`.)

## Context

- Rule E-50 (2026-12-02) put every credential on agent.dfx.swiss.
  [ADR-470](470-platform-key.md) read "central" as
  "usable on every platform device": the platform key is wrapped for **every** certified platform device, and each one
  opens every person's credentials.
  That made every runner device a holder of every credential of the platform.
- Today the runner process on each device (inventory in pull request #538, with file and line):
  - logs Claude subscriptions in: the setup-token relay drives `claude setup-token` in a terminal on the host
    (`login/relay.py`), the full login and the mailbox automation drive Chromium with Playwright and read the magic
    link over IMAP (`login/automation.py`, `login/sandbox.py`, `login/unattended.py`); the platform install profile
    installs the `login` extra and Chromium (`login/profile.py`), the installer downloads Claude Code for the host
    (`install/hosttools.py`), and `doctor` checks it (`login_cli`);
  - renews further subscriptions at the provider's token endpoint (`quota/renewal.py`) and measures every
    subscription's quota (`quota/subscription.py`, `quota/further.py`, `quota/operator.py` until 2026-12-27, `quota/reader.py`) and the
    platform key's spend (`quota/openrouter.py`);
  - reads operator secrets from files: subscription token files (`OPERATOR_SUBSCRIPTION_DIR`, `model/operator.py`; ended on 2026-12-27, section 5a),
    the operator's GitHub token (`OPERATOR_GITHUB_TOKEN_FILE`, `github/operator.py`), the platform OpenRouter key
    (`OPENROUTER_KEY_FILE`, `model/provision.py`) and the OpenRouter management key of the DFX key issuer
    (`OPENROUTER_MANAGEMENT_KEY_FILE`, `dfxkeys/`);
  - holds the platform key and the credential keys `CK` of every person, opens every credential record and seals `CK`
    for the platform key (`platformkey/sync.py`, `credentials/`, `orgs/keys.py`);
  - hands model credentials in plaintext to the gateway in the VM (`model/gateways.py`, `PUT
    /v1/sessions/{id}/credential`), so the runner process can read every provider credential it provisions;
  - executes every operation and device request that needs a credential: all `github.*` operations with the
    connection's token and the identity's signing key (`github/`), GitHub connect by device flow (`github/device_flow.py`),
    `mail.find` (`mail/`), `dfx.debug` (`dfxdebug/`), `credential.check` and `mailbox.check` (`login/requests.py`), the
    revocation at GitHub (`github/revoke.py`), the branch keeper (`github/keeper.py`, HOT-43, ADR-497, ADR-504
    §6: GitHub reads with the acting person's identity, and for a migration renumbering a merge commit it builds from
    an export of the session's workspace, signs with the identity's signing key or the organization's App, pushes by
    moving the branch ref and imports into the workspace), the moved-target check (`github/moved_target.py`, which
    left the runner with ADR-1316 P9b: the hub runs it, `agent_hub.movedtarget`) and the
    periodic
    reads of the pull requests' outcome with the acting person's identity (`contexts/outcomes.py`, HOT-53, runner
    migration `0054_pull_outcomes`);
  - runs the full login's browser in a login VM on its own device (`LOGIN_SANDBOX=vm`, a work VM of scope `login`,
    `login/sandbox.py`, ADR-100 §3), which holds the magic link and the login session;
  - on a Mac controller, calls the MDM's API with the operator's credential through the connector `MAC_MDM_COMMAND`
    (`mac/mdm.py`, `mac/service.py`, `agent-runner mac devices`; ADR-325 §6a);
  - on a pool device with the CI controller `agent-ci`, holds the private key of the GitHub App "agent CI" in a key
    file of the controller's account (`app.key_file`, `<base>/app.pem`; `ci/repos.py`), mints installation tokens with
    it and calls GitHub: open pull requests, definitions, head tarballs, statuses, release pull requests (`ci/github.py`,
    `github/app.py`; spec 16 §18); `agent-ci setup` (`ci/setup.py`, spec 16 §17.9) converts the manifest code into
    that private key, writes it into the key file and reads the App's installations with a JWT signed by it;
  - reads the tool state of a claimed hosted orchestrator from its guest in plaintext - with the agent's key pair,
    which opens what its user can read (KM-40) - seals it under the owner's `CK` in `runner.orchestrator_state` and
    opens it again for the move to another VM (`orchestrator/moves.py`, migration `0049_orchestrator_state`; ADR-320
    §4);
  - opens the owner's `github` and `personal_rules` records at every session start, for the login line of the session
    context and the personal harness rules (`sessions/harness.py`, `rules/session_request.py`).
- The hub application is blind by design ([ADR-003](003-zero-knowledge-hub.md), [§5](../KONZEPT.md#k-5)): it must not
  take these functions over in its own process.
  Changed by rule E-83 (2026-12-14) for one function: the hub reads the pull requests of the core repositories itself with a read-only GitHub App ([ADR-1137](1137-the-hub-keeps-the-pull-requests-of-the-core-repositories.md)).

## Decision

**Scope of the words.**
In this decision and in every note that points to it, "runner device" means a runner device
of the platform: a platform device that provides VMs for the sessions and the work of the platform (session, work,
browser, test and CI VMs, dedicated Macs).
The central executor's host starts no VM and is no runner device (section 2a).
A device of an organization - a customer's own hardware, also the
own Mac of ADR-074 - falls under rule E-62 as well, but every step below applies to it only with open decision
D-538-1 (section 9); until then it is the recorded exception of section 6 and keeps what it runs today.
Where a
sentence names devices of an organization itself, that sentence holds.

### 1. Two roles

- **Runner device (hardware).**
  Authenticates to the hub as a device, takes orders, creates, starts, stops and deletes
  Lima VMs from the golden, reports capacity, health and metrics, and carries data between the platform and its VMs.
  It holds no platform key, no `CK`, no credential record, no operator secret and no signing key; it opens no
  credential, calls no provider with a credential and runs no login program.
  Claude Code and Chromium are not
  installed on its host.
  `GUEST_OPERATOR_ROOT` stays: it concerns the VMs only ([ADR-465](465-operator-profiles.md)
  §6).
- **Central executor.**
  A principal of the platform that runs on a host the platform operates – never on a runner
  device; by decision D-538-2 of the owner, changed on 2026-12-16 (section 9), it runs on the hub host, never on a runner device.
  It runs no subscription login (section 2a, since 2027-01-02).
  It is the only holder of the
  central platform key (section 5), the only holder of any platform key after the strip (P6), and runs every
  function of section 2.
  It is enrolled and certified in the platform log exactly as a
  platform device today (`device_certify`, [04-crypto.md](../spec/04-crypto.md) §4.8), so every existing verifier and
  key holder treats it as one (ADR-471 self-join, wraps of §6.3).
  Its **role** is named in addition by a root-signed
  **central certificate** (`{cert: {device, seq, v: 1}, sig}` under `P‖"central-cert\0"`, `device` a device the
  verified platform log certifies at `seq`), an object outside the platform log as the platform-key certificate of
  ADR-470 §1 is, so that older verifiers do not stop at an unknown entry type.
  Only new code reads it: the hub routes
  credential work only to devices named there (P1), and the central platform key is wrapped only for them (P5, section 5).
  A runner
  device is never named in a central certificate, and a central executor runs no VM and reports no VM capacity, so no
  session is placed on it.
  More than one central executor may run; the existing election of the measuring device picks one per owner for the
  periodic work, and any of them answers a request.
  No second central executor now: by D-538-2 as changed on 2026-12-16 the central executor runs only on the hub host, and a second one would be a new decision of the owner (answered on 2026-12-16 by the orchestrator under the owner's delegation of that day).
- **"Sealed to the central executor".**
  Before P5 this means sealed to the device key of every certified central
  executor (one recipient entry each, as the wraps of 04-crypto.md §6.3), so a replaced executor loses nothing; from
  P5 it means sealed to the central platform key (section 5), and P5 re-seals everything stored before under the
  device keys (the orchestrator state of section 2, the operator's secrets).
  Never the platform key of ADR-470, which
  every runner device holds until P6.
  Narrowed 2026-12-15 (pull request #1320): the content of one operation, which is never stored at the hub, is sealed before P5 only to the one central executor the hub names for that operation (section 4b point 2), not to every certified central executor.
  Only that executor keeps it, sealed to its device key, for the execution and at least 30 minutes after the operation ended; a replaced executor loses its open operations and the re-delivery of its ended ones, which then end `answer_lost`.
- **The hub stays blind.**
  The central executor shares no key, account or process with the hub application; the hub
  stores what it stores today (ciphertext, wraps, signatures, metadata) and routes work to the central executor by
  rights and metadata only.
  Since 2026-12-16 the central executor shares the host with the hub (D-538-2): the hub application stays blind as a process, but the host boundary between them is gone (section 8, "Compromised hub host").
  Changed by rule E-83 (2026-12-14): the hub application also holds the key of a read-only GitHub App and keeps the pull requests of the core repositories in the clear ([ADR-1137](1137-the-hub-keeps-the-pull-requests-of-the-core-repositories.md)).

### 2. What moves where

- Function today on the runner: Setup-token relay, full login, mailbox automation (`claude.login`), `credential.check`, `mailbox.check`
  - Amended 2027-01-02: the logins (`claude.login`, `program.login`) go to a runner device and never to the central executor, which keeps `credential.check` and `mailbox.check` (section 2a); what follows is the state before.
  - Central executor: The same handlers in the central executor; Claude Code is installed on its host only (the setup-token relay and the full login's `claude auth login`, as a host process until open decision D-538-4 decides otherwise, section 8); the login's Chromium runs only in the login VMs (row below).
    The hub offers these device requests only to a central executor.
- Function today on the runner: Renewal of further subscriptions, quota of every subscription, the operator pool's quota, the platform key's spend
  - Central executor: The central executor's periodic tasks; the election of ADR-090 §4 runs among central executors only.
- Function today on the runner: Operator subscription token files
  - Central executor: Further subscriptions of the operator with `use: pool` ([ADR-090](090-every-subscription-logged-in-centrally.md) §3), logged in centrally; since 2026-12-27 a token file is no subscription and no device reads one (section 5a).
- Function today on the runner: Operator GitHub token file
  - Central executor: A GitHub identity record of the operator (company record of the operator organization, [ADR-078](078-github-identities.md)).
- Function today on the runner: `OPENROUTER_KEY_FILE`, `OPENROUTER_MANAGEMENT_KEY_FILE`
  - Central executor: Platform secret records authored by the operator and sealed to the central executor (section 1) - not to the platform key of ADR-470 (the step (c) of ADR-470 §6), which every runner device holds until P6 and which would widen their readers.
    The DFX key issuer runs in the central executor.
- Function today on the runner: Platform key, `CK` of every person, sealing `CK` for the platform key
  - Central executor: Only central executors receive wraps of the central platform key (section 5, P5); new secrets are sealed for it; the platform key of ADR-470 leaves the runner devices with the strip (P6).
- Function today on the runner: Model credential in plaintext to the gateway in the VM
  - Central executor: The central model relay (section 3).
- Function today on the runner: The CI controller's GitHub App "agent CI" (private key in `<base>/app.pem` of `agent-ci`, installation tokens, the GitHub calls of spec 16 §18) and its creation by `agent-ci setup` (`ci/setup.py`: conversion of the manifest code into the private key, the installation reads with the App's JWT)
  - Central executor: The central executor holds the App key and makes the GitHub calls; it also converts the manifest code and reads the installations, so a new or re-issued App key is written only as a record of the central family, never into a key file of a pool device (the steps in the platform browser stay);
    the pool device's controller receives the client ID and the installation IDs as configuration, and the open jobs, their definitions and the head archives as data and reports the results back to it, which sets the statuses and opens the release pull requests (P4).
- Function today on the runner: The registry token of the CI controller's image builds (`<base>/registry/<host>.json` of `agent-ci`, under the withdrawn exception of section 6) and the registry calls it is used for (reading the manifests of the build rules' tags, uploading, writing the commit and channel tags), as well as its check by `agent-ci registry set`
  - Central executor: The central executor holds the token as a record of the central family and makes the registry calls; the pool device's controller hands it the image archive its CI VM built, as data (P4).
    Amended 2026-12-16 (pull request #1396): the hub runs the loop of the build rules and orders the build VM on any runner device, the image archive comes over the archive channel, and the token is a new one issued for the central executor (section 4c).
- Function today on the runner: The operator's MDM connector of the dedicated Macs (`MAC_MDM_COMMAND`, [ADR-325](325-dedicated-mac.md) §6a), which calls the MDM's API with the operator's credential
  - Central executor: The central executor makes every MDM call of the connector - `devices`, `device`, `clear-activation-lock`, `erase`, `install` (the bootstrap package `agent-mac-bootstrap`) and `command` (the state of a command) - and runs the MDM follow-up of `MdmEraser`, also after a DFU restore (re-enrollment, package, Setup Assistant pane;
    [17-dedicated-mac.md](../spec/17-dedicated-mac.md)); the Mac controller asks it for the erase and the follow-up of its box by serial, reads the state from it and keeps the DFU restore, which needs no credential (P4).
- Function today on the runner: The branch keeper's merge commit for a migration renumbering (ADR-504 §6, ADR-386 §3): export of the session's workspace, merge, signature with the identity's signing key or the organization's App, ref move at GitHub, import into the workspace
  - Central executor: The central executor computes, signs and pushes the merge; the export and the import are sealed between the guest's boot key and the central executor like the transfers of `github.merge_base` and `github.commit` (section 4); the runner keeps only the timing of the round (when the session is idle) and carries the ciphertext.
    A guest without a boot key keeps the old path until its VM moves (P4).
- Function today on the runner: The hosted orchestrator's tool state across a VM switch ([ADR-320](320-hosted-orchestrator.md) §4): read from the guest in plaintext, sealed and opened under the owner's `CK` in `runner.orchestrator_state`
  - Central executor: The guest seals its state to the central executor's key and the runner stores only that ciphertext, in a table of its own that P4 adds (never in `runner.orchestrator_state`, which holds only rows sealed under `CK`); for the move the central executor opens it and seals it to the boot key of the new VM's guest (section 3), so the runner never sees the agent's key pair (P4).
    A guest without a boot key cannot seal: from P4 the runner seals the plaintext state such a guest gives to the central executor's public key, into the same new table, and writes no new row under `CK` (it sees that plaintext as today until the VM moves to a golden of P3 or later, section 4).
    With P4 the runner re-seals every row left in `runner.orchestrator_state` at each of its starts: it still holds `CK` until P6, opens the row, seals it to the central executor's key into the new table and deletes the row.
    The strip requires that `runner.orchestrator_state` is empty (section 6), so it deletes no state an orchestrator still needs, and `hardware_only` counts only that table.
- Function today on the runner: The GitHub login in the session context ("GitHub of the task owner: connected as …"): every session start opens the owner's cached `github` record under `CK` on the runner to read the login (`sessions/harness.py` `github_login`)
  - Central executor: The central executor reads the login from the owner's `github` record and hands it with the session's harness data sealed to the guest's boot key, like the personal rules (P4); a guest without a boot key gets the line from the runner as today until its VM moves (section 4).
    After the strip no runner opens the record.
- Function today on the runner: The owner's personal harness rules: every session start opens the `personal_rules` record under the owner's `CK` on the runner (`rules/session_request.py` through the credential cache; [ADR-344](344-personal-harness-rules.md), level 4 of [ADR-478](478-harness-rules-on-four-levels.md)), and `rules.set` of the level `personal` writes it there
  - Central executor: The central executor opens the record and hands the rules to the session sealed to the guest's boot key of section 3 (the runner carries them and cannot read them), and runs `rules.set` of the level `personal` as the device author that holds `CK` (P4, before the strip removes `CK` and the credential cache).
    The organization and workgroup levels (under `OK` and `WK`) stay with the runner's scope keys until P7 and then follow section 4a.
    Decided by the orchestrator on 2026-12-15 under the owner's mandate of that day, reversible by the owner (Q4): `rules.set` of the level `personal` is built within P4 and executed by the central executor; the check of its quote stays on the runner until P7.
- Function today on the runner: `github.*`, `mail.find`, `dfx.debug`, `github.connect`, `github.pull_status`, the revocation at GitHub, the branch keeper's reads and the moved-target check (`github/moved_target.py`, which left the runner with ADR-1316 P9b: the hub runs it, `agent_hub.movedtarget`), the pull requests' outcome reads (HOT-53)
  - Central executor: Executed by the central executor (section 4); the outcome reads, the branch keeper's reads and the moved-target check are coordination and go to the hub by rule E-88 ([ADR-1316](1316-hub-work-runs-only-on-the-hub.md) P8 and P9, D-4 open, D-5 decided and built by P9b; section 4b points 6 and 7).
    `github.pull_status` goes with ADR-1316 P2 (the hub answers from its state).
- Function today on the runner: GitHub reads with a credential the rows above do not name: the conflict watch ([ADR-608](608-every-session-on-a-pull-request-learns-of-its-conflict.md)), the auto-merge facts (ADR-695), the approval gate (ADR-871), the webhook feed (ADR-798), the operator user audit (KOR-47) and the fetch of the organization's skills (ADR-433)
  - Central executor: Part of P4 by the orchestrator's decision of 2026-12-15 under the owner's mandate of that day, reversible by the owner (Q2): they leave the runner devices with P4.
    Where [ADR-1316](1316-hub-work-runs-only-on-the-hub.md) places one on the hub - the watch (P3), the auto-merge facts (P5), the approval gate (P10), the webhook feed and the operator audit (P12) - the hub takes it (rule E-88, the newer rule), and the central executor only what ADR-1316 D-3 leaves to it.
    The fetch of the organization's skills, which ADR-1316 does not name, runs on the central executor.
- Function today on the runner: The CI controller's loop with its GitHub and registry calls
  - Central executor: The loop and every GitHub and registry call run on the central executor, the hub orders the CI VMs like any other VM, and the image archive travels over the archive channel of section 4b point 3 (the orchestrator's decision of 2026-12-15 under the owner's mandate of that day, reversible by the owner, Q3); it is designed in an amendment of its own within P4.
    Moving the live App key and the live registry token is left out of that amendment (live credentials).
    Where [ADR-1316](1316-hub-work-runs-only-on-the-hub.md) moves the coordination part of the CI controller (P11a) or the CI job queue (P11b) to the hub, that placement wins (rule E-88).
- Function today on the runner: The Telegram bridge of the hosted orchestrator ([ADR-706](706-telegram-channel-of-the-hosted-orchestrator.md)): the runner opens the `telegram_bot` record, holds the bot token, calls Telegram and answers `telegram.link`
  - Central executor: The bridge with its token and `telegram.link` (the orchestrator's decision of 2026-12-15 under the owner's mandate of that day, reversible by the owner, Q5, variant A; P4); until then it is a named open deviation in [KONZEPT part D](../KONZEPT.md#d-offen), at the latest until P6.
    Moving the live bot token is left out of P4 (a live credential).
    ADR-1316 P12 counts the bridge (WP-34) among the coordination to move; whether a part that holds the token goes to the hub is its D-3, and until it is decided the token stays with the central executor (rule E-62).
- Function today on the runner: The full login's browser in a login VM on the runner device (`LOGIN_SANDBOX=vm`, ADR-100 §3)
  - Superseded 2027-01-02 by section 2a: the browser stays on a runner device, in an ordinary work VM; what follows is the state before, and its container mode goes with the pull request section 2a names.
  - Central executor: The login VMs move with the login: the central executor keeps `LOGIN_SANDBOX=vm` and starts each login's VM on its own host - one VM per login, holding no key of the central executor, isolated from its home, store and keys as today from the runner's - so the browser a person drives through the screen of ADR-106 never runs as a process on the host that holds the keys;
    `vnc.open {kind: "login"}` is routed to the central executor, which serves the VM's `x11vnc` through the tunnel as the runner does today.
    The scope `login` of the work VMs is removed from runner devices with P6.
    Amended 2026-12-16 with the owner's words (quoted verbatim): "ich kann nicht glauben dass es für sowas eine eigene vm braucht, und wenn dnn kannst ja ne extra lim vm dafür daneben aufbauen".
    They decide two things only: the owner doubts that a login needs a VM of its own, and if one is needed, it runs in a separate Lima VM next to the hub host.
    The rest of this amendment is the proposal of pull request #1448, worked out on the orchestrator's request to propose a lighter way, and confirmed by the orchestrator on 2026-12-19 under the owner's standing rule: on the hub host the logins of the central executor do not run in nested VMs inside the hub host's VM.
    Target: each login runs in its own container on the hub host, which already runs Docker - one container per login, removed with the login, under its own unprivileged user.
    The container mounts and reaches none of the central executor's keys, the operator's secrets or another login's directory, and has its own network boundary: only the provider's sign-in pages and the login's mailbox, as the outside boundary of the work VMs allows.
    The token is still created by the login program in the central executor, never in the container.
    Reason: ADR-100 §3 wants every login in its own browser sandbox, separated from the other logins and, by this section, from the central executor's keys; a container with its own user and no key mounts gives that separation for the minutes of a login.
    What it does not give compared to a VM is a kernel of its own: the container shares the hub host's kernel, so an escape through the kernel reaches the hub host; that is the remaining difference.
    If that difference is judged not enough, the login VMs run in a separate Lima VM next to the hub host's VM on the Mac that runs it, reached over the existing internal path and never nested.
    That is the owner's second option in the words above and needs its own VM definition in the operator's infrastructure records.
    Built as an opt-in setting by pull request #1860: `LOGIN_SANDBOX=container`, the only setting that admits the runner on a Linux aarch64 host (`agent_runner.login.container`, central-executor.md §2).
    The container's network boundary as built: the browser reaches only HTTPS to a fixed list of the provider's sign-in hosts (`login.container.SIGNIN_HOSTS`), through a proxy of the executor that refuses every other name before it is resolved and every address that is not a public internet address.
    The login's mailbox is not on the list: the executor reads it over IMAP, never in the browser.
    Amended 2026-12-24: the list also holds the hosts the sign-in pages embed (`login.container.EMBEDDED_HOSTS` and `EMBEDDED_HOST_RE`: the pages' scripts at `assets-proxy.anthropic.com` and `s-cdn.anthropic.com`, and the hCaptcha that attests the request for the sign-in mail).
    They were read from the provider's sign-in page in the image's browser; refused, the page had no scripts and could request no sign-in mail.
    They are destinations of the proxy only, never of a login's authorize URL.
    The containers run in the service account's own rootless Docker engine; the executor never uses the host's system engine (central-executor.md §2).
    Building it confirms nothing: the confirmation is the orchestrator's of 2026-12-19 above (pull request #1846), and the hub host's hold of section 7 stayed in force until a person approved the activation of the container mode on the hub host; the owner's approval of 2026-12-21 ended it (pull request #1962, central-executor.md section 2).

### 2a. A subscription login runs in an ordinary work VM (amendment of 2027-01-02)

The owner decided on 2027-01-02 (rule [E-110](../KONZEPT.md#e-110)) that a login which renews a subscription runs where a session's work runs.

- **Why.**
  On the hub host every login started a browser in a container beside the hub, and many logins at once used up the memory of that host.
  The container had a proxy and a list of destinations of its own, which had to follow every change of a provider's sign-in pages.
- **Where.**
  A login gets an ordinary work VM of a runner device: the image, the browser, the network boundary, the size and the native screen of every task session's work VM.
  It has no kind of VM, no proxy and no list of destinations of its own.
- **Which device.**
  The hub offers a login only to a device whose heartbeat names its work VMs (`workvm_disk_base_mib`) and which is no central executor (`agent_hub.requests.purposes.HOSTS_LOGINS_SQL`).
  The announced features do not tell: every runner announces the logins and `vnc`, also one without work VMs, whose login would open no native screen.
  A runner of the release before reports its work VMs in the same way.
  After a restart a device serves no login until a heartbeat names them again.
- **No device qualifies.**
  Then no device is preferred: the tool and the web say that no device serves the login, and nothing is sent.
  The reason they show can be an older runner (`device_outdated`), also where the work VMs are what is missing.
- **Never at a central executor.**
  The hub knows one by its announcement `host.central_executor` or by its central certificate, whatever its system.
  It offers it no login and refuses one sent there (`403 device_not_assigned`).
  The executor starts none itself, and answers a login it gets all the same, from an older hub or from before its update, with the link for the person's own browser; it starts no container for it.
- **No browser on a runner's host.**
  A runner device without work VMs answers a login it gets all the same with that link (`no_sandbox`), which the tool and the web show already.
  `LOGIN_SANDBOX=process` counts only in `TEST_MODE`; elsewhere it is read as `vm` and refuses no start, so an update stops no runner that still has it set.
  One case stays unseen: a runner of the release before that has work VMs and the setting `process` reports its work VMs all the same, and runs the browser on its host until its update.
- **Queue.**
  The login waits in the queue of its device (`WorkVms.queue`) under the same admission as every start, in the order of the waiting starts there.
  On a runner connected to the hub the starts of sessions wait at the hub, not in that queue, so a login can take room that frees before a session's start that waits longer.
  It waits at most until the rest of its request is as long as the wait for a sign-in mail; then the link goes to the person instead, and room that frees later goes to another start.
  Logins take their room from the existing pool and queue of the work VMs, so they have no capacity bound of their own: no limit of their memory, no limit of how many run at the same time, and no pool or queue of their own.
  A limit on how often the platform repeats its own login after failures is no such bound.
  So the runner asks the hub for no place before a login (`POST /v1/device/sign-in-places`, pull request #5741) and never looks at the free memory of its host for one.
  That measurement belonged to the logins in containers: on a device whose host has little memory free, a login would have waited for its place and never reached the queue of the work VMs or the link.
  The expiry of a request therefore never moves, and the wait for the work VM counts in it.
  Only a runner of a release before this one still asks for places; the hub answers it as before.
  This wait is by design, so it raises no alert `workvm_start_wait` and never makes the doctor's queue check fail.
- **What differs from a session's work VM.**
  Only the owner of the row: a login has no session, task or organization, so no credit is checked and nothing is billed, and the hub's tickets, which belong to a task, do not cover it.
  It never comes from the warm pool.
- **Secrets.**
  The login program and the token stay in the runner's process, never in the VM.
  The VM sees the sign-in page, the address, the code or link of the mail and the session of the provider; the mailbox's password never enters it.
  It is deleted when the login ends, fails or is cancelled, also before the login got it, never returns to the warm pool and never serves a session.
  No job runs in it, so the platform keeps no output of it, and the runner's log names neither address, link, code nor token.
- **A check for humans** opens the native screen of that VM to the login's owner ([ADR-106](106-vnc-when-a-human-is-needed.md)).
  The platform never answers it, hides no automation and fakes no browser.
- **The platform's own logins.**
  The central executor measures and renews, so it finds the refused renewals, and it has no work VM.
  It starts no login for them and reports the need with the blocker `manual` at once, so the owner is asked.
  The gap: while a central executor measures, no subscription logs itself in again, also not with a mailbox.
  Closing it needs an order of the hub to a runner device that holds the record's key, which does not exist.
- **The checks.**
  `credential.check` and `mailbox.check` need no browser, and the central executor still takes both.
  A client that asks for a device by a login purpose, as for the check of a subscription of the second program (`program_parallel`), gets a runner device, which carries the check out as well.
- **Keys.**
  The runner device that serves a login opens the record and seals the new login, so it needs the `CK` of the person or the credential key of the organization.
  The strip of P6 and the rule that only a central executor reads an organization's key ([ADR-1892](1892-subscriptions-owned-by-an-organization.md) section 6) must therefore not be carried out for the devices that serve logins before a login can be stored without that key.
  Measuring and renewing stay with the central executor alone (rule [E-95](../KONZEPT.md#e-95)).
- **Rollout.**
  The hub goes first: from then on each new login goes to a runner device, and an older runner serves it in its own work VM already.
  A login that runs at the executor when the hub is replaced goes on there to its end.
  An executor of a release before this one still starts its own logins in containers until it is updated; an updated one starts none, also not one that waited during its update.
  Then the runner devices and the executor follow.
- **What a following pull request removes**, once this one is released: `agent_runner.login.container`, `src/agent_runner/login/image`, the settings `LOGIN_SANDBOX=container` and `LOGIN_CONTAINER_IMAGE` and the checks of the login image in `scripts/release/runner_update.py`.
  With them go the places: `agent_runner.login.slots`, `agent_runner.login.memory`, `agent_hub.requests.places`, the route `POST /v1/device/sign-in-places`, the field `waits` of a request and, by a migration of its own, the table `hub.sign_in_place`.
  The hub's part may go only once no runner asks for places any more.
  Until then all of them exist, and no login of a runner of this release reaches them.

### 3. Model access through the central model relay

- The gateway in the VM keeps its role towards the session (session token, model allow-list, budget, usage journal,
  [05-runner.md](../spec/05-runner.md) §10.2), but its upstream is the **central model relay** of the central
  executor, never a provider.
  The runner provisions the gateway with the relay's URL and a **session grant**: a token
  the central executor issues for exactly one session, valid while the session is active, sealed to the guest
  gateway's key of the current boot (an X25519 key the guest creates in memory and reports in its session start
  answer).
  The runner carries the sealed grant and cannot open it.
- **Cryptography in the guest (P3).**
  Creating the boot key and opening sealed items needs X25519 and HPKE, which the
  Python standard library lacks.
  With P3 the guest agent gets the `cryptography` wheel pinned in `images/versions.json`
  (the one KM-41 already allows for `/opt/agent-orch`), installed for the guest agent's own system account and
  readable by no session account, so the session sandbox can neither import it nor read the boot key.
  KM-37 ("the
  guest has no cryptography library at all") and its import-boundary test
  (`tests/platform/test_import_boundaries.py::test_guest_and_doubles_use_the_standard_library_only`) change with P3
  to name this exception, as they name KM-41's; the boot key never leaves the guest agent's memory.
  (Note of step P3, part 1, as built: the guest agent has no system account of its own - its control process, which
  holds the boot key, runs as root, its API process as `platform` -, so "its own system account" is root: the wheel
  is root's with no access for group or others, and `platform` cannot read it either.
  "The current boot" is the
  current start of the control process: the key is in that process' memory only, so a restart of the process within
  one boot of the VM draws a new one.
  A second test holds the stdlib-only rule and names the exception as well,
  `tests/platform/guest/test_server.py::test_guest_imports_only_the_standard_library`.
  What holds for the session
  accounts is that they reach neither the guest agent's library in `/opt/agent-guest/crypto` nor the boot key, which
  lives only in the control process' memory: the base image's own `python3-cryptography` package
  (`/usr/lib/python3/dist-packages`, a dependency of cloud-init on Ubuntu 24.04) may exist and be importable by them,
  but it is not the guest agent's library, holds no key, and the control process refuses it (the `samefile` check of
  `agent_guest.bootkey`).
  Section 7, step P3.)
- The relay checks the grant, picks the access (own subscription, API key, operator pool, platform key – the order of
  §10.1), injects the provider credential, streams the answer unchanged and reads usage, refusals and exhaustion from
  it.
  (Amended by [ADR-818](818-the-hub-chooses-the-subscription-of-a-session.md) §9, 2026-12-08, rule E-73: the
  relay does not pick; the hub decides which access a session runs on, and the relay executes the hub's order and
  reports what it reads to the hub.)
  Quota measurement therefore sees every request of every session centrally; the polling of the usage endpoint
  stays for the windows the answers do not carry.
- No provider credential ever reaches a runner device or a VM.
  A grant that leaks gives model access for one session
  until it ends, metered to that session.
- *Amended by [ADR-1027](1027-agent-programs-provider-families-and-access-kinds.md) (owner decision 12.12.2026): the
  relay also carries the keys and logins of the provider families `openai` and `google` (credential kinds
  `openai_api_key`, `openai_subscription`, `google_api_key`, `google_subscription`, sealed only to the central
  executor), for the agent programs Codex and the Antigravity CLI `agy`.
  There is no exception to E-62 (for `openai` replaced by decision A of 2026-12-14, next bullet): the runner
  never opens, checks, stores or provisions them, and their check, login and renewal are device requests of the
  central executor (section 2).
  They plug into the relay's interface per provider family (section 3a, pull request
  #1030, P3 part 2), which must land before a session of these families can run; until then the hub fails such a start with `combination_unavailable`, detail `relay`.*
- *Amended by [ADR-1027](1027-agent-programs-provider-families-and-access-kinds.md), section "Amendment (2026-12-14,
  pull request #1069)" (owner decision 14.12.2026: „codex und claude vollständig identisch machen“; it supersedes owner
  decision 1 of 12.12.2026 in ADR-1027 for the family `openai`): the second agent program (`codex-app-server`, family
  `openai`) runs exactly like the first.
  Its credentials `openai_api_key` and `openai_subscription` are records of
  the owner under the owner's credential key `CK`, like `claude_subscription` and `anthropic_api_key` (no longer
  sealed only to the central executor), and take the first program's dual path: the central model relay while a
  relay is online (section 3a, "Rollout"; the relay opens them as it opens the Claude records, row `openai`), the
  direct path otherwise (the runner opens the record under `CK` and hands it to the guest's gateway, which injects it;
  the program holds only the session's gateway token).
  There is no program-only host, path or operator step.
  **This
  widens the open deviation of E-62 to the family `openai`**: two new credential kinds are opened by runner devices
  and handed to the guest's gateway, and the OpenAI login and renewal run on the first program's paths.
  Under [E-78](../KONZEPT.md#e-78) point 8 only the owner may do that.
  The instruction of 14.12.2026 (10:05 UTC) was verified by the platform as the owner's instruction, sent through the owner's orchestrator.
  It reports the owner's words „entscheide das selbst“ and, in the same text, the orchestrator's choice of decision A with its four conditions; so the party that reports the delegation is the party that made the choice, and the owner sent that instruction (platform-verified).
  Decision A (amended 2026-12-14, pull request #1176): runner devices may open `openai_api_key` and `openai_subscription` on the direct path exactly as they open the first program's credentials.
  This replaces the decision of 12.12.2026 that these keys never go through a runner device, for the family `openai`, and holds only until P6, which ends it for both programs (section 7).
  Four conditions bind it: (1) every protection of the first program's credentials applies, proven by the same tests, extended; (2) the record of ADR-1027 and of the addendum of 2026-12-14 to [E-78](../KONZEPT.md#e-78); (3) DEV first, staging and production only through the normal release path, with `multi_agent` off there until the acceptance on DEV passed;
  (4) nothing else of the security model changes, and if decision A would weaken a property the first program has today, the work stops and reports it.
  The owner's earlier instruction of 14.12.2026 (06:39 UTC) says verbatim: "If parity would weaken a security property, name it in one line with evidence and choose the variant that keeps it."
  Condition 4 of the instruction of decision A (10:05 UTC) implements that clause.
  The ChatGPT plan login (`openai_subscription`) is allowed like a Claude subscription; its
  token is injected by the gateway or the relay and never reaches the program's sandbox.
  The previous bullet holds
  for the family `google` (`google_api_key`, `google_subscription`): relay only, sealed only to the central
  executor.*
- **Devices of an organization** (a customer's own hardware): their sessions' model traffic would pass DFX's central
  relay.
  That is open decision D-538-1 (section 9); until it is taken they keep today's model provisioning, as part of
  the recorded exception of section 6, and the central relay opens no credential of an organization only because one
  of its own devices runs a session.

### 3a. The relay protocol (P3, pull request #1030)

Added 2026-12-12 (pull request #1030, the owner's order of 2026-12-12 that the remaining work of this decision is one
task).
This section fixes the wire between the guest's gateway, the runner, the hub and the central model relay, and
the interface through which further provider families plug in (ADR-1027 adds `openai` and `google` on it without
changing the relay).
Nothing in it decides an access: the hub's access order of
[ADR-818](818-the-hub-chooses-the-subscription-of-a-session.md) §5 names it, the relay executes it.

**Parties and path of one session.**

1. *Boot key.*
   The guest names the public boot key of its control process in every session start answer (04-crypto.md
   §4.15b).
   The runner keeps it (`runner.session.boot_key`) and reports every new value to the hub as the outbox item
   `relay_key {session_id, boot_key, at}`; the hub keeps the newest per session (`hub.relay_key`).
2. *Grant order.*
   The hub lists to every valid central executor that announced the feature `central.relay` the live
   sessions it serves: `central.relay.sessions[]` of `GET /v1/device/state` =
   `{session_id, device_id, org_id, owner_id, boot_key, family, access, grant_id}` - only sessions on platform devices
   whose runner announced `model.relay` and that have a reported boot key; `access` is the session's current access
   order (ADR-818 §5, the same object as `sessions[].access`), `family` its binding (ADR-791), `grant_id` the newest
   grant the hub holds for its boot key when this executor issued it (null: none, or its executor is no longer valid
   or no longer announces `central.relay` - any executor answers, §1, so a failed one strands no session).
   A session
   whose newest grant another valid executor issued is not listed to this one, so each session has one executor.
   Every live session is listed.
   Devices of an organization are never listed (D-538-1).
3. *Issue.*
   For a listed session without a grant this executor holds for its current boot key (`grant_id` null, or
   a grant it lost or ended while the session was briefly out of its list) the central executor draws a grant
   (`grant_id` a UUIDv7, `token` 32 random bytes), keeps only `SHA-256(token)` with the session, the boot key and the
   time in its store (`runner.relay_grant`), seals the grant document to the boot key (04-crypto.md §4.15d) and posts
   it: `POST /v1/device/relay-grants {items: [{session_id, grant_id, boot_key, sealed}]}`.
   The hub stores an item only
   from a valid central executor that announced `central.relay` and only while `boot_key` is the session's current
   one (`hub.relay_grant`, appended, never changed; the newest per session counts).
4. *Carry.*
   The runner gets `sessions[].relay {grant_id, boot_key, sealed}` and provisions the guest with the relay
   form of `PUT /v1/sessions/{id}/credential`: `{relay: {grant_id, sealed}, access, models_allowed,
   provider_allowlist?, budget?}` - no `upstream_base_url`, no `auth_value`, no secret.
   It provisions only a grant
   whose `boot_key` is the one its guest reported last.
   The runner holds the ciphertext and cannot open it.
5. *Open.*
   The guest's control process opens `sealed` with its boot key, checks that the document names this session,
   and hands the API process a credential whose upstream is `<relay>/<wire>` and whose header is
   `Authorization: Bearer <token>`.
   The gateway keeps every check of 05-runner.md §10.2 (session token, turn gate,
   allow-list, budget, usage journal) and adds no provider header: the injection is the relay's. The answer names
   the key of the current start, `{grant: "opened" | "stale", boot_key}`: a grant the boot key cannot open is
   `stale`, and the runner reports that key as in step 1 (the renewal after a restart of the control process: a new
   boot key, a new grant).
6. *Relay.*
   The relay at the central executor (named by a central certificate it verifies itself, no setting;
   listening on `RELAY_LISTEN`, reached at
   `RELAY_URL` through the host's TLS front) takes `POST <relay>/<wire>/<path>`, finds the grant by the hash of the
   bearer token, checks that the grant is the hub's newest for a session the hub still lists, that the wire is its
   family's and the path one of the wire's routes, takes the provider credential of the session's **current
   order** (section "Access kinds" below) as the last pass resolved it (after each desired state and every 30
   seconds, never inside a request), injects it, forwards to the family's upstream, streams the answer back
   unchanged and reads usage, refusals and the windows of the answer on the way.
7. *Report.*
   The relay reports to the hub as the central executor: `access_observation {session_id, seq, status, at,
   model?, retry_after?}` (ADR-818 §6, unchanged in form; accepted from a valid central executor for sessions on
   platform devices) for every `401`, `403`, `429`, `402` and refused model, and the windows an answer carries
   (the rate-limit headers of a subscription) as `quota` readings of the access it served, at most one per access per
   60 s, as the measuring device (P2).
   So quota measurement sees every request; the polls stay for windows no answer
   carries.
   (Amended 2026-12-14, [ADR-818](818-the-hub-chooses-the-subscription-of-a-session.md) §6: a runner's `401`, `403` or `402` of a further subscription may also name `record_version`; the relay names none, so the hub judges the relay's refusals by the time of its write of the record, as before.)
   The usage of a request for billing stays the guest's `usage` record (05-runner.md §10.4): the relay
   books nothing twice.
8. *End.*
   A grant ends when the hub no longer lists its session to the executor, lists a newer grant for it, or the
   session's boot key changed; a request with an ended grant is `401` with the wire's error shape.
   (Amended 2027-01-01: while the relay has not loaded its grants, after a start or after the device lost its certificate, a token it does not know is `503` instead, 05-runner.md §10.2a.)
   A desired state
   without the list ends nothing.
   A grant that leaks gives model access for one session until then, metered to that
   session.
   The relay's own refusals are no observation of the access, and for a relayed session the hub takes
   `access_observation` only from its executor (the session's runner sees the relay's answers, not the provider's).

**Grant document** (04-crypto.md §4.15d): body JSON
`{v: 1, grant_id, session_id, device_id, executor, family, wire, relay, token, issued_at}` (04-crypto.md §4.15d) - `relay` the base URL of the
relay (`https://…/relay/v1`), `wire` the wire name, `token` b64u of 32 bytes.
Sealed with the single-shot HPKE of
04-crypto.md §1 to the boot key, `info = P‖"relay-grant\0"‖session_id`, empty AAD.
Not authenticated (§4.15b): a
runner host that names a key of its own can seal a grant of its own; it gains nothing it did not hold, because the
relay accepts only tokens it issued.

**Access kinds and credentials** (the hub's order, ADR-818 §5): `subscription`/`own` - the owner's `claude_subscription`
record, opened by the central executor through the platform key (ADR-470 §3); `api_key`/`own` - the owner's
`anthropic_api_key`; `subscription`/`shared` - the further subscription `subscription_id`, opened and checked against its
sealed use for the session's organization (ADR-090 §3, the check of ADR-818 §5 executed at the relay); `subscription`/
`file` - refused as `missing` (no token file is read at the relay, and since 2026-12-27 the hub orders none, section 5a); `platform` - the platform key record `platform_model_key` (section 2), with the organization's daily
budget of the guest gateway unchanged.
A check that fails is reported as `access_refused {session_id, seq, reason}`
by the central executor (the reasons of 05-runner.md §10.1) and the request is refused; the relay takes no other
access.
An order without an access or with a wait refuses every request until the next order.

**The interface for further families.**
A *family* is the unit of ADR-791 (a session is bound to one); a *wire* is the
HTTP protocol between the agent program and the provider.
The relay holds a registry of families
(`agent_runner.relay.families.FAMILIES`), each with exactly one wire and, per access kind, an *injection*:
the credential kind it opens, the upstream setting it forwards to and the headers it sets from the opened record.
A
wire (`agent_runner.relay.wires`) defines its routes, where the model of a request is (body or path), its
usage meter (JSON and server-sent events), its refusals (`model_not_in_plan`, context overflow), its window headers
and its error shape.
The relay's grant check, order, credential resolution, streaming and reporting are the same for
every family; adding a family is a registry entry plus, for a new wire, one wire module and the guest gateway's routes
for it - never a change of the relay's design, of the grant or of the protocol above.

- Family: `claude`
  - Wire: `anthropic-messages`
  - Routes (`<relay>/<wire>` + path): `POST /v1/messages`, `POST /v1/messages/count_tokens`; model in the body
  - Access kind → credential kind → injection: `subscription` → `claude_subscription` → `Authorization: Bearer <token>` and `oauth-2025-04-20` appended to `anthropic-beta`; `api_key` → `anthropic_api_key` → `x-api-key: <key>`
  - Upstream setting: `MODEL_UPSTREAM_ANTHROPIC`
- Family: `openrouter`
  - Wire: `anthropic-messages`
  - Routes (`<relay>/<wire>` + path): as `claude`
  - Access kind → credential kind → injection: `platform` → `platform_model_key` → `Authorization: Bearer <key>`
  - Upstream setting: `MODEL_UPSTREAM_OPENROUTER`
- Family: `openai` (ADR-1027)
  - Wire: `openai-responses`
  - Routes (`<relay>/<wire>` + path): `POST /v1/responses` (JSON and server-sent events; usage in `response.completed`); model in the body
  - Access kind → credential kind → injection: `api_key` → `openai_api_key` → `Authorization: Bearer <key>`; `subscription` → `openai_subscription` → `Authorization: Bearer <access token>` and the account header the record names
  - Account header of the subscription: `chatgpt-account-id: <account>`, as on the direct path (`agent_runner.model.provision`)
  - Backend path of the subscription: the wire's `/v1/responses` goes to the backend's `/responses`, as on the direct path (`agent_guest.relay_gateway.UPSTREAM_PATHS`)
  - Records: the owner's under `CK` (amendment of 2026-12-14, section 3), opened by the relay through the executor's credential cache exactly as the `claude` records, never from the records sealed only to the central executor; the headers and the upstreams are those of the direct path (`agent_runner.model.provision`)
  - Upstream setting: per injection: `MODEL_UPSTREAM_OPENAI`, `MODEL_UPSTREAM_OPENAI_SUBSCRIPTION`
  - Upstream base: both are the direct path's fixed bases, no device setting (`agent_runner.model.access.UPSTREAMS`)
- Family: `google` (ADR-1027)
  - Wire: `gemini`
  - Routes (`<relay>/<wire>` + path): `POST /v1beta/models/{model}:generateContent`, `:streamGenerateContent` (`alt=sse`), `:countTokens`; model in the path
  - Access kind → credential kind → injection: `api_key` → `google_api_key` → `x-goog-api-key: <key>`; `subscription` → `google_subscription` → `Authorization: Bearer <access token>`, the project the record names
  - Upstream setting: per injection: `MODEL_UPSTREAM_GOOGLE`, `MODEL_UPSTREAM_GOOGLE_SUBSCRIPTION`

The rows `openai` and `google` are the interface ADR-1027 builds against; this decision builds `claude` and
`openrouter`.
A wire's usage record in the guest keeps the fields of `usage` (05-runner.md §10.4) whatever the
provider calls them; the renewal of a short-lived subscription token of any family is the central executor's
(ADR-090, P2), never the relay request's.

**Rollout.**
The hub names `relay` in `central.functions` while a valid central executor that announced
`central.relay` is online (the presence rule of the routing, `agent_hub.central.store.online`); only then, and only
for a guest that reported a boot key, a runner that announced `model.relay` provisions the relay form - for new
sessions and at the next renewal of a running session's provisioning (05-runner.md §10.2), so none loses model access.
When no such executor is online any more (the only one crashed), the hub names no `relay`: new sessions start with
the direct provisioning, and the next renewal of a relayed session provisions it directly again instead of keeping the
dead grant; once an executor is online again the sessions return to the relay the same way.
A guest without a boot
key keeps the old provisioning until its VM is replaced (section 4); the runner's minimum guest stand is raised to the
guest of this step (`ADR-538-P3-relay`).
Without an online central executor that announced `central.relay` nothing
changes.

**Grants of test runs** (added 2026-12-26, [ADR-2970](2970-a-test-run-gets-model-access-through-a-grant-of-its-own.md)).
Beside the sessions the relay serves placed test runs that asked for model access, each through a grant of its own.
The hub lists them in `central.relay.runs`, the executor seals to the key the run's VM made and posts to `POST /v1/device/run-relay-grants`, and only the target of the run's attempt gets the ciphertext.
Such a grant names its models and a token limit, ends with its attempt and at the latest 90 minutes after its issue, and never replaces the grant of a session.
Unlike a session's token, which only the guest's gateway holds, the token of a run is readable by the root of its VM.

### 4. Operations and device requests with credentials

- The pull requests' outcome reads (HOT-53) move with P4 as well.
  The repository and number of a task's pull request are also at the hub: the link body the session's device registers is sealed under the workgroup key (04-crypto.md §4.11a, `POST /v1/device/pr-links`).
  Superseded by rule E-88: the outcomes and obligations of merged pull requests come from the hub's own state ([ADR-1316](1316-hub-work-runs-only-on-the-hub.md) P8), not from the central executor (section 4b point 6, pull request #1320).
  The hub's `POST /v1/device/pr-outcomes` (03-api.md §6.1)
  accepts today only items of sessions that ran on the reporting device; with P1 it also accepts a device named in a
  central certificate for sessions on platform devices, with the session's workgroup checked as today.
- The hub routes every operation type whose execution needs a credential (`github.*`, `mail.find`, `dfx.debug`, and
  `web.request` of ADR-904 S1b) and
  every device request of that kind (`claude.login`, `credential.check`, `mailbox.check`, `github.connect`,
  `github.pull_status`, and `vnc.open` of `kind` `login`, ADR-106) to a central executor - for sessions on platform devices; devices of an organization are the
  recorded exception of section 6 until D-538-1.
  The device request `github.release_review` of [ADR-1821](1821-one-step-production-release-of-dfxswiss-agent.md) section 7 (2026-12-24) goes to a central executor only, as `model.check` does: no runner device ever takes it, neither of the platform nor of an organization.
  Registration, rights and dedupe at the hub do not change.
- The runner keeps the operations that act on VMs (`workvm.*`, `test.run`, `browser.*`, `subagent.*`, `mac.*` - whose
  MDM call goes to the central executor (section 2) -, task operations).
  Where a GitHub operation touches a workspace, the runner only carries ciphertext between the central
  executor and the guest: `github.checkout` – the central executor fetches the archive and seals it to the guest's key
  of the current boot (the key of section 3); the guest opens it and writes it into the workspace.
  `github.commit` –
  the guest seals the workspace snapshot to the central executor's key, which builds, signs and pushes (also the
  merge commit of `merge: true`).
  `github.bundle` – the central executor builds the Git bundle and seals it to the
  guest's boot key; the guest writes it to `bundles/<owner>/<name>/git.bundle`.
  `github.merge_base` – the central
  executor merges and seals the merged tree with its conflict markers to the guest's boot key; the guest writes it
  into the checkout, and the resolution goes back with `github.commit` as above.
  The branch keeper's merge commit for
  a migration renumbering (section 2) - the guest seals the export of the workspace to the central executor, which
  merges, signs and moves the branch, and seals the merged files back to the guest's boot key for the import.
  The
  signing keys stay central.
- **A guest without a boot key.**
  A VM from a golden before P3 has no boot key and no cryptography library of the guest
  agent (section 3).
  Its sessions keep the old path - plaintext provisioning by the runner and plaintext workspace transfers and
  personal rules - until the VM moves to a golden of P3 or later: the runner sees from the session start answer that
  the guest reports no boot key and does not switch that session.
  With P3 the runner's minimum guest stand
  (`guest_stand`, [05-runner.md](../spec/05-runner.md) §3.9) is raised, so such VMs are replaced (`vm replace`) as
  they become idle; the strip of a device (P6) requires that every VM of it runs a guest of P3 or later.

### 4a. Session content is sealed between the platform and the guest

- What a runner carries for a session – prompts, results, journal records, checkpoints, workspace archives and
  snapshots – is sealed end to end between the guest of the VM and the party that reads it (the person's client, the
  central executor), with the guest's key of the current boot (section 3, from P3) and a **session key**: a fresh key
  per session that the central executor creates and seals to that boot key.
  The central executor reads what a session
  needs from the workgroup's content with the workgroup key it holds and seals it under the session key; the guest
  never receives an organization or workgroup key.
  The runner keeps no scope key of an organization or workgroup; it
  forwards opaque items and their metadata (sizes, IDs, sequence numbers, times) and can neither read nor use them.
- **The path between the persons' clients and the session key** is open decision D-538-3 (section 9), and P7 starts
  with it: who seals and signs the session's events under the workgroup key for the readers (today the runner, as the
  executing device, E3/E5 of 04-crypto.md §6.4), who checks a prompt's author signature (B2) before it is sealed to
  the session key, and where the dedupe key `dk_e` (04-crypto.md §2) is derived after P7.
  The same decision places
  every other function that needs the workgroup key on the runner today: the pull-request tag `HMAC(pk_e, …)` and the
  sealed link body (04-crypto.md §4.11, §4.11a) with the link's registration (`POST /v1/device/pr-links`, ADR-072 §8,
  CI-02), the involvement rows of a session's operations (`POST /v1/device/pr-involvement`, ADR-650 §2), the CI
  area's reads of those links (spec 16 §18.6) and its `ci.check` events (ADR-691).
  With option (a) the central
  executor does all of them - it runs the GitHub operations from P4 and holds the workgroup keys.
  Until that decision
  the runner keeps doing these as today (open deviation in part D).
- **The attachments of a prompt and the files of the window** are session content the runner opens with the
  workgroup key today: it fetches every chunk from the hub, decrypts it with `WK`, writes the files as an archive on
  its host and imports them into the workspace (`prompts/attachments.py`, `prompts/deliver.py` `place_files`,
  ADR-109 §5), and the follow-up `{session, files}` of `terminal.attach` does the same outside a prompt
  (`terminal/requests.py`, ADR-544).
  With P7 the party that seals a prompt to the session key (D-538-3) fetches,
  checks and opens them and seals the files to the session's guest, which imports them; the runner carries
  ciphertext and writes no plaintext file on its host.
- **The list of this section is an inventory, not a definition.**
  The rule is the first bullet: after P7 the runner
  process reads or seals no session content.
  P7 therefore starts with a complete inventory of `src/agent_runner`
  against that rule; whatever it finds beyond the paths named here takes the place of its kind (content of an
  operation on a VM: sealed between the guests; an event or a record for readers: the party D-538-3 names; a function
  of the workgroup key: the central executor; a check on content: the guest), and P7 is done only when the inventory
  is empty.
- **Two more groups read session content in the runner process today, and D-538-3 places them as well** (section 9):
  - *The platform read tools* of a session (`get_task`, `get_task_messages`, `get_whiteboard` and the others, also
    across workgroups): the runner opens the events with the scope keys it holds (`queries/projection.py`,
    `load_scope_key`, `open_event`) and hands the session the plaintext.
    With P7 the central executor, which holds the
    workgroup keys, answers them and seals the answer under the session key; the runner carries the request and the
    answer as opaque items.
    The read scope of ADR-089 does not change with it: the central executor applies it as
    the runner does today, including the condition that the session's device is assigned to the workgroup that is
    read and the answer `unavailable` otherwise (ADR-089 §2, the exception of E-11).
    After P7 that condition is a
    rule of which device serves which workgroup and no longer a question of keys; ending it would be a decision of
    the owner of its own, which this decision does not take.
  - *The operations section 4 leaves on the runner* (`workvm.*`, `test.run`, `browser.*`, `subagent.*`, `mac.*`, task
    operations): the runner executes them from their parameters, and their results pass through it.
    Each kind has
    its own place:
    - `workvm.*`, `test.run`, `browser.*` and `subagent.*` act on VMs of the runner's own host, so they stay with the
      runner.
      It drives the browser VM (`workvm/browser.py`), so it sees the text a session types there - also a
      password - and fetches the downloads and screenshots; it sees the commands and the output of the jobs in the
      work and test VMs, and the prompt of a new subagent.
      What P7 removes from the runner process is their content:
      the parameters and results are sealed between the session's guest and the guest of the VM that executes them,
      once the work, test and browser VMs have a boot key (a step of P7, as for the workspace mirror), and the runner
      keeps what it needs to act on the VM (kind, size, scope, IDs, times, exit state).
    - The runner also **checks** this content today, and the same step of P7 moves each check into the session's
      guest, which reads the parameters and the workspace anyway; from then they are made only there: the size of the VM from the `agent-resources` declaration of the script in the workspace
      ([ADR-390](390-work-vm-size-from-the-script.md), `workvm/resources.py`), the two refusals for a public repository
      ([ADR-552](552-tests-of-public-repositories-run-on-github-actions.md), a `test.run`
      that concerns only public repositories, `repo_not_allowed`, and a `workvm_exec` of `agent a38 run` for one,
      `params_invalid`), the join of duplicate `test.run` requests by `kind`, `command`, `cwd`, `size`,
      `timeout_seconds` and the workspace digest (`workvm/testrun.py`; the guest hands a digest over these fields),
      the formal checks of the sealed parameters of these operations (`operations/pipeline.py` step 1; the guest
      makes them against the same contracts) and the
      hold of `agent a38 run` and `agent a38 job` before the Review 1 comment
      ([ADR-655](655-full-suite-after-review-1.md), `workvm/full_suite.py`).
      The two refusals for a public repository were withdrawn on 2026-12-23 (addendum of ADR-552).
      The guest hands the runner the outcome as
      metadata next to the sealed parameters - the declared size with its reason, or the refusal code - and the runner
      acts on that; it no longer reads the script or the command.
      The facts these checks need from GitHub (whether a
      repository is public, whether the Review 1 comment of the head exists) come from the central executor, which
      runs the GitHub reads from P4.
      Residual: a compromised guest can skip these checks for its own sessions; they
      save cost and order work, they protect no secret, and the size stays bounded by the device's `WORKVM_MAX_SIZE` and its
      free resources.
    - The `browser.action` event of every browser step (action, target, typed text - masked for a password field -,
      URL and title, no picture since the ADR-085 amendment of 2026-12-12; `workvm/browser.py` `_action_event`) is built by the runner and sealed
      under the workgroup key today.
      It is one more function that needs the workgroup key on the runner (the list
      above): with P7 the browser VM's guest builds the record and hands it sealed, and the party D-538-3 names for the
      session's events writes the event.
      The same holds for the `browser.state` event (device-authored, with the URL)
      and for the **live picture**: the runner reads every JPEG frame of the screencast from the browser VM and seals
      it under `k_frame`, derived from the workgroup key (`workvm/browser_live.py`, ADR-085 §6).
      From the same step
      the browser VM's guest hands each frame sealed to the central executor, which holds the workgroup key and seals
      it under `k_frame` for the viewers - with option (a) and with option (b) of D-538-3, as for the logs, because a
      guest never receives a workgroup key; the runner carries ciphertext.
    - The **screen** of `vnc.open` (ADR-106): only kind `login` moves to the central executor (section 4).
      For kind
      `session` (the screen of a session's browser VM) the runner draws the tunnel key and splices the RFB stream in
      its own process today (`vnc/requests.py`, `vnc/tunnel.py`), so it sees the screen and every key the person
      types there - also passwords and second factors.
      With the boot key of the browser VM (the same step of P7) the
      tunnel key is agreed between the person's client and the browser VM's guest, sealed to that guest's boot key,
      and the runner splices ciphertext.
      Kind `mac` (`mac/screen.py`) is part of the residual of the dedicated Macs
      below.
    - The CI controller's hold of ADR-655 §4 asks the runner's `review` answer (`ci.area.Area.review`, `full_suite.reviewed`), which reads
      the runner's records of `github.comment` (the comment's text and its `a38` result).
      From the same step the
      central executor, which runs that operation from P4, answers `review` for the CI controller.
    - Task operations (`human.question`, `human.approval`, `person.request`, `task.complete`, `task.set_title`,
      `task.mode`) and the review operations `review.verdict` and `security.report` (executed on the runner without
      a credential, `reviews/executors.py`) act on no VM.
      Their text - also the summary, the evidence and the findings
      of a verdict or report - is session content and takes the path of the session's events: sealed
      under the session key by the guest, written by the party D-538-3 names; the runner sees the type and the IDs,
      and for the review operations the `repo`, `number`, `head_sha`, `outcome` and the profile as metadata.
      The check of the quote of `task.mode` against the person's verified prompt (ADR-098 §3, "The quote is checked on
      the device", `modes/quote.py`) opens that prompt with the workgroup key: it is one more function of the list
      above and moves to the party D-538-3 names for checking a prompt's author signature (B2), which holds the
      verified prompt; the runner gets only the outcome (accepted, or `mode_not_instructed`).
      The same check of the
      quote of `rules.set` ([ADR-478](478-harness-rules-on-four-levels.md), `rules_not_instructed`) moves with it.
    - `mac.*`: a dedicated Mac is a box of its own, which the runner reaches over SSH as `agentctl`
      ([17-dedicated-mac.md](../spec/17-dedicated-mac.md)); it is no VM, runs no guest and gets no boot key in P7.
      The commands a session runs there, their output, the mirrored workspace and the Mac's screen of `vnc.open`
      kind `mac` (with what a person types there) pass the runner process in plaintext.
      This is a named residual with an end of its own: a controller on the Mac that holds a key per order,
      to which the session's guest seals, is a step after P7 that no package of this decision contains; it stays
      part of the open deviation in part D, with its own target there, until the owner orders it.
      Until these steps a stripped runner reads this content in its process: a residual of section 8.
      The sentence above ("can neither read nor use them") holds for a runner only when both groups have moved, and the
      open deviation of rule E-62 in part D ends only then, not with the first release of P7 - for the dedicated Macs
      only with their own step.
- **Boundary B4** ([00-overview.md](../spec/00-overview.md) §3, [PLATFORM-DESIGN.md](../PLATFORM-DESIGN.md)): until
  P7 the guest holds no scope key and gets the plaintext of its own workgroup from the runner.
  With P7 it holds, in
  memory and for the current boot only, the session keys of its own sessions; B4 changes accordingly and gets a note
  there.
- **Organization and workgroup keys leave the runner devices (P7).**
  This is the last step of P7: it comes only
  after every function of this section that needs the workgroup key has moved (the read tools, the events and
  records, the frames, the logs, the attachments, the quote checks), so no step leaves the runner with a function
  whose key it no longer holds; until then the runner keeps its scope keys and does what has not moved yet as today.
  With that last step the recipient rule of
  section 5 extends to the scopes `org` and `wg`: among platform devices only the central executors are W2 recipients
  of them, wrappers apply it, recipients re-check it, and the hub refuses such wraps for other platform devices under
  W3 and deletes those it holds.
  The scheduler's `keys_pending` (ADR-075 §3, ADR-471 §2) judges a runner device of
  the platform by the feature its P7 release announces (sealed session content, as `log.platform_join` is announced
  today) **and** by a central executor holding a wrap of the workgroup's current key, instead of by the device holding
  the workgroup key; so a device without a running VM of the workgroup can still be chosen and boot its first VM, and
  a session waits as `keys_pending` (reason: the central executor lacks the key) instead of stalling while the central
  executor's catch-up runs.
  The guest's boot key is a precondition for delivering a session, not for placing it.
  The client of an admin of each organization with platform access
  rotates every organization and workgroup key of that organization once (04-crypto.md §5.10), deciding it from the
  root-signed central certificates and the verified logs, not from a list of the hub; so no epoch a runner device
  copied protects anything sealed after P7.
  Residual: content sealed before that rotation under an epoch a runner
  device copied stays readable for it (section 8).
- **Where the central executor gets the organization keys.**
  It receives them exactly as a certified platform device
  receives them today: it joins every organization with platform access by itself
  ([ADR-471](471-platform-devices-serve-every-organization.md)) and gets the organization and workgroup keys over the
  existing wraps of the key holders (04-crypto.md §6.3) – possible because it is a device the platform log certifies
  (section 1); no new key path and no new consent rule is added, and the hub stays blind.
  From P7 the runner devices
  of the platform are no longer recipients of those wraps (above).
- **Devices of an organization** (a customer's own hardware) are outside this section until open decision D-538-1 is
  taken: they keep their own organization keys as today, and the central executor never receives keys of an
  organization only because one of its own devices runs a session.
- Today the runner opens prompts and session records with the keys of the organization (05-runner.md §2, §6); that is
  part of the open deviation of rule E-62 until package P7.
- Residual, stated plainly: the host of a VM controls its memory and disk.
  A runner whose host is compromised can read
  a running session's content inside its VM; sealing removes the content from the runner process, its store and its
  logs, not from an attacked host (section 8).

### 4b. The operation protocol (P4)

Amended 2026-12-15 (pull request #1320, step P4 part 0): this section fixes the wire of section 4 between the guest, the session's runner, the hub and the central executor, so the code of P4 follows one protocol.
It covers the operations and pre-checks of section 4, and states what of the pull requests' outcome reads and the branch keeper is left to the central executor after [ADR-1316](1316-hub-work-runs-only-on-the-hub.md) (rule E-88, points 6 and 7).
Rule E-88 is the newer rule of the owner: where ADR-1316 gives a function to the hub, the central executor does not take it, and where ADR-1316 leaves a part open (its D-3, D-4, D-5), this section points there.
ADR-1316 §2 counts an operation a session requests as execution; its execution with a credential stays with the central executor by rule E-62, as ADR-1316 D-3 says for the credential functions today.
The other items of step P4 (section 7, step 5) keep their own texts.
Nothing in it changes registration, rights or dedupe at the hub.
The formats are 04-crypto.md §4.15f and §4.15g, the endpoints 03-api.md §4.16a and §8.3, the runner's part 05-runner.md §12.5.

**1. Hand-over per session.**

- The session's runner marks a registration `handover: true` only for a session whose guest reported a boot key (section 3) and runs a guest with the guest change of P4, `ADR-538-P4-transfer`.
- Such a registration also names the boot key the runner holds for the session, the key the result of point 3 is sealed to, with the runner's signature over it (point 3, 04-crypto.md §4.15f).
- That guest change brings the guest's part of this section: it takes the key of the executor the hub named for an operation from the runner, seals the items of point 2 to it and opens the results of point 3.
- The hub routes a credential operation to a central executor only when its registration names `handover: true` and the registering runner announced `central.handover`; the executor is the one that answered the operation's pre-check, chosen by the rule of P1 (03-api.md §8.3).
- A registration without `handover` is executed by the session's device as before, also from a runner that announced `central.handover`.
- So a guest without a boot key, or without the guest change of P4, keeps the old path, as section 4 says: the runner "does not switch that session".
- Compatibility: a runner sends `handover` only to a hub whose `limits.api` is 6 or more, and announces `central.handover` only to such a hub, so an older hub never routes by the announcement alone.
- A handed-over session runs every operation of section 4 centrally, also those with an archive; so no runner marks `handover` before the direct channel of point 3 for archives (D-538-6) is built.

**2. Content up: sealed to the central executors.**

- What the stored form of an operation leaves out (03-api.md §10, "Stored forms": for example the `body` of `web.request`) is sealed by the guest to the central executor the hub named (04-crypto.md §4.15g) and carried with the pre-check request.
- The executor that answers the pre-check keeps that content sealed to itself, and the registration routes the operation to that executor (03-api.md §8.3); the registration itself carries no content.
- The workspace content an operation needs goes up as an archive (point 3, point 5).
- The hub keeps such an item only in its memory and never stores it.
- The hub, not the device, decides which central executor takes an operation (rule E-76): before the pre-check the session's device asks the hub for the operation's route, and the hub names one executor by the rule of P1 (03-api.md §4.16a, `central-checks/route`).
- The device only checks that executor's central certificate and device key against its own verified platform log, and the guest seals the item and every archive of the operation to exactly that executor; the registration routes the operation to it.
- An item is sealed once under a fresh data key, and only that key is sealed to the executor, so the format stays the same when an item later has more recipients (from P5 the central platform key).
- This narrows "sealed to the central executor" of section 1 for the content of one operation: before P5 one recipient, the executor the hub named, instead of one entry per valid central executor.
- What section 1 protects - that a replaced executor loses nothing - does not hold for this content: it is never stored at the hub, and only the named executor keeps it, sealed to its own device key, for the execution (the parameters, the git metadata and the snapshot) and at least 30 minutes after the operation ended (the whole result, point 3).
- A replaced executor therefore loses its open operations, as follows, and the re-delivery of its ended ones, which then end `answer_lost` (point 3); nothing stored at the hub is lost.
- When the named executor goes offline or loses its certificate before it answered the pre-check, the pre-check fails `check_lost`; when that happens between the answer and the registration, the registration is `rejected` with `params_lost`; both mean that nothing ran, both are retryable, and a new attempt starts with a new route.
- An operation the executor accepted and then lost keeps the rule of P1: it waits until the session's device reports it `expired` (03-api.md §4.16a).
- Every request and every answer of the protocol stays within the hub's default body limit of 1 MiB, so no call of it is a large transfer of ADR-1191 §5; what is larger is an archive of point 3.
- The named executor's key comes from its central certificate in the desired state and the device key of the runner's verified platform log; the runner hands it to the guest.
- For the guest it is unauthenticated exactly as 04-crypto.md §4.15b says for the boot key: a runner whose host is compromised can name a key of its own, and gains only what it reads in plaintext until P7 anyway (section 4a).
- The executor executes only parameters whose stored form equals the `params` of the operation's `operation.params` event, so an item cannot change what the hub registered.

**3. Results down: sealed to the boot key.**

- The central executor seals the whole result of an operation to the session's boot key (04-crypto.md §4.15f); the stored form of the result event stays content-free (03-api.md §10).
- The boot key reaches the executor through the hub, so the session's runner signs `{boot_key, operation_id, session_id}` with its device key (label `handover-boot`) in the registration and in a request for re-delivery; the hub hands the signature on, and the executor verifies it against the device key of its own verified platform log before it seals.
- So the hub cannot read a result by naming a key of its own; a substitution of the key needs the session's runner, the residual of a compromised runner host of section 8.
- The executor keeps the whole result only in its own store, sealed to itself; no runner device and no hub table holds it.
- A small result travels through the **transfer relay** of the hub (03-api.md §4.16a): a store in the memory of the hub's process, modelled on the laptop bridge's (`agent_hub.hostbridge.relay`), with a bounded size per item and never written to a table.
- A value is taken as the laptop bridge takes it: the receiver reads it without taking it, and takes it only once it has stored or handed it on, so a failure in between leaves it for the next try.
- The hub records that a value is due and that it came (metadata only), hints `reconcile` to the receiver when it came, and names it in the receiver's desired state; so a receiver tells "not there yet" (`pending`) from "lost" by the hub's answer, never by a time of its own (rule E-76).
- The executor puts a result into the relay before it reports the operation's result event, so a result event the session's device sees has its result in the relay unless the hub lost it.
- Every value the executor gives the session's device through the relay - the sealed result, each key item of a data key, the pre-check answer and the git metadata answer - is signed with the executor's device key (label `central-answer-sig`, 04-crypto.md §4.15f).
- Every part and answer of the archive channel is signed with the same key under its own label (`archive-channel`, with the part's number, 04-crypto.md §4.15f).
- The session's runner verifies that signature against the executor's key in its own verified platform log before it hands anything to the guest or its store.
- So the hub cannot put a result of its own in place of the executor's; what remains is the residual of a compromised runner host (section 8), which carries these values anyway.
- A restart of the hub loses what it held, and what that means depends on whether the operation ran, as for the laptop bridge (`params_lost`, `answer_lost`):
  - lost parameters or a lost pre-check answer: nothing ran, so the executor answers the pre-check `params_lost`, or the session's device fails it `check_lost`, both retryable;
  - a lost result: the operation ran, so it is never failed as retryable; the session's device asks for the result again, and the executor answers from its own sealed copy, sealed anew to the session's current boot key;
  - the executor keeps its own sealed copy at least 30 minutes after the operation ended, and answers a re-delivery it can no longer serve with `result_gone` (03-api.md §4.16a);
  - the hub decides when a re-delivery has failed: it answers the session's device `gone` once the executor answered `result_gone` or 30 minutes passed since the recorded request for re-delivery, and only on that answer does the device fail the operation `answer_lost`, whose message says that it ran and that its effect must be checked before it is asked again.
- A large archive takes the chunked form of 04-crypto.md §4.15f: one random data key per transfer, sealed once to each recipient, and parts bound to the operation, the session and their number.
- Large archives downwards are the trees of `github.checkout` and `github.merge_base` and the bundle of `github.bundle`; upwards the commit snapshot of `github.commit` and the workspace listing of `github.merge_base` (point 5).
- A sealed result above the relay's bound of 256 KiB that carries no archive (for example `web.request`, `dfx.debug`, `mail.find` with bodies) takes the same chunked form with the kind `result`, at most 64 MiB, over the same channel; so every result type has a path.
- Its descriptor (size, parts, `sha256`) travels only inside the seal to the boot key, as an archive is named, so nothing the relay holds lets the hub confirm a guess of the content.
- Decided on 2026-12-16 by the orchestrator under the owner's mandate of 2026-12-15 (finish every open pull request, decide alone), reversible by the owner (pull request #1357): the header of every chunked transfer travels only inside the seal that names it, next to the key item of its data key (04-crypto.md §4.15f and §4.15g).
- Downwards that seal is the result sealed to the boot key or the git metadata answer sealed to the runner's device key; upwards it is the item sealed to the named executor, which carries the descriptor with its kind and the key item.
- The archives of the branch keeper (`keeper_export`, `keeper_import`) are defined in the same form; whether they are used depends on ADR-1316 D-4 (point 7).
  Superseded in part by ADR-1316 (work package P9a, #1965, decision D-4): they are never used - no platform commit lands on a task branch, and a header that names `keeper_export` or `keeper_import` is refused (`header_invalid`).
- **The transport of such an archive is decided (D-538-6, section 9, decided by the orchestrator on 2026-12-15 under the owner's mandate of that day, reversible by the owner): directly between the session's runner and the central executor through the executor's TLS front, as the gateway reaches the relay (section 3a).**
- The runner carries only ciphertext and the hub sees only metadata (the operation, the kind, the size); small results stay on the transfer relay.
- The channel (03-api.md §4.16a, "The archive channel"): the runner authenticates with the session device's identity (a request signed with its device key, as every device request), the executor with its central certificate, the TLS name of its front and its device key, with which it signs every answer of the channel.
- The executor takes only parts of an operation the hub routed to it from that device, or of a pre-check the hub named it for.
- Its address is routing metadata of the hub: the executor reports the URL of its channel, its setting `ARCHIVE_URL`, in a new outbox item `central_channel {url, at}` (03-api.md §4.16a and §6.1).
- The hub appends each report as routing metadata and never changes or deletes it (E-66); the newest row per executor counts, and the hub names it in the answer of the route and in `central.transfers`; a wrong address gains nothing, because the runner takes only answers signed by the named executor.
- It gives the parts of a result only to the device that registered the operation, or to the device a request for re-delivery came from (the session's current device, also after a move of the session), and only while it keeps its copy of that result.
- Its bounds: an archive at most 512 MiB (05-runner.md §12.1), a large result at most 64 MiB, parts of at most 1 MiB in order, one transfer per operation and direction at a time.
- These are the target of step P4 and not built; until they are, no session is handed over.

**4. Git metadata of a session.**

- The facts the runner keeps per session and repository today are the preparation of a merge (`runner.merge_prep`), the workspace digest (`runner.workspace_state`), the base commit (`checkout.base_sha`) and whether the directory holds git's modes (`checkout.modes_kept`).
- Most of them are paths, blob SHAs, counts and commit IDs, but the preparation of a merge also holds the literal lines of its conflict markers (`merge_prep.markers`), which are file contents (E-67).
- For a handed-over operation the session's runner seals them with the parameters to the executor the hub named (04-crypto.md §4.15g, kind `gitstate`).
- The executor returns the new values sealed to the device key of the session's runner through the transfer relay (04-crypto.md §4.15f, the git metadata answer, kind `gitstate`), never in the stored form of the result event; so no marker line reaches an event or a hub table, and the session's device keeps the values in its store as today.
- The changed files of a preparation (`merge_prep.changed`) have no bound, so a `gitstate` item or answer above the relay's 256 KiB takes the chunked form of 04-crypto.md §4.15f (kind `gitstate`, upwards sealed to the executor, downwards to the runner's device key) over the archive channel.
- The relay then holds no clear header: upwards the `gitstate` item carries only the envelope of the transfer (its descriptor, kind and key item), downwards the git metadata answer sealed to the runner's device key names the descriptor and the key item travels next to it.
- The executor posts a git metadata answer only for the workspace operations that change a session's git state - `github.checkout`, `github.merge_base` and `github.commit` - and none for any other operation (for example `mail.find`, `dfx.debug`); the runner expects one only for those.
- The git metadata answer is lost or kept like the result: the executor posts it before it reports the result event, keeps it with its own copy of the result for the same time, and re-seals it to the key of the requesting device with every re-delivery (signed as above); `peek` answers `gitstate_lost` when the hub lost it.
- The session's runner takes the git metadata answer before it hands the result to the guest, but holds it unapplied; it writes the values to `runner.merge_prep` and `runner.workspace_state` only once the guest has opened the result and imported its archive, as the runner today stores a preparation only after the import.
- So a `gone` for the git metadata can come only while the result is still undelivered, and the failure below stays consistent with point 3 (the session never holds a result whose git metadata its runner lacks).
- When the hub answers `gone` for the git metadata or for the result, the session's device drops the held values, does not hand the result to the guest, fails the operation visibly (`answer_lost`) and marks the repository's merge state unknown, so a later `github.commit` with `merge: true` is refused until `github.merge_base` runs again; it never keeps a stale preparation silently.

**5. Pre-checks and the facts of the registration.**

- For a handed-over session the central executor answers the checks of a registration that need a credential: the GitHub identity, the hold for a connection and the hold for access (05-runner.md §12 step 3), and the facts of H3a, H3b, H3c and H4c (03-api.md §8.3).
- The session's runner makes the checks that need no credential as today and sends a pre-check request through the transfer relay.
- The executor answers with the outcome, the facts and the dedupe fields, sealed to the device key of the session's runner (04-crypto.md §4.15f, the pre-check answer).
- The runner then registers with those facts, holds or rejects as today; registration, rights and dedupe at the hub do not change.
- The workspace: the runner of a handed-over session reads no workspace for an operation; the guest takes the one snapshot or export at the operation's request, before the pre-check, as the runner takes it today (05-runner.md §12 step 3).
- The guest hands the runner its metadata for the checks that need no credential: the number of files and bytes, the workspace digest of `runner.workspace_state` (paths, blob SHAs and modes, E-67) and the outcome of the secret scan with the same patterns.
- `github.commit`: the snapshot goes up sealed to the named executor (kind `commit_snapshot`) with the pre-check request; the executor compares it with the parent tree and answers the local tree SHA, the tracked artefacts and `no_changes` in the pre-check answer, and the runner takes the tree SHA as the dedupe field as today.
- The executor keeps that snapshot for the execution, so the commit uses exactly the snapshot the checks saw.
- `github.merge_base`: the guest's export goes up as a listing of paths, blob SHAs and modes without content (kind `workspace_listing`); the executor compares it with the head's tree and the stored digest of the `gitstate` item and answers `workspace_dirty` or passes.
- On execution it sends down only the files that differ from that listing (kind `merge_base`), as the runner's import of only the changes does today.

**6. Outcome reads of pull requests.**

- The outcomes and the obligations of merged pull requests come from the hub's own state, work package P8 of [ADR-1316](1316-hub-work-runs-only-on-the-hub.md) (rule E-88); the instruction of an obligation is a notice the hub writes to the session, its work package P4.
- So the central executor takes none of it: it reads no outcome, no review facts of ADR-1153 and hands no instruction, and this protocol adds no route or list for it.
- This supersedes the outcome reads at the central executor of section 2 (the row of `github.*`), section 4 (the first bullet), section 7 step 5 and section 10 (the line of ADR-387).
- Until P8 of ADR-1316 is built, the runner devices report outcomes and obligations as today (03-api.md §6.1, `POST /v1/device/pr-outcomes`); for the hub's access to repositories that are not core repositories, ADR-1316 D-2 is open.

**7. Branch keeper.**

- The branch keeper's round, its reads and the moved-target check run on the hub, work package P9 of [ADR-1316](1316-hub-work-runs-only-on-the-hub.md) (rule E-88); the central executor takes none of it.
- This supersedes "the runner keeps only the timing of the round" of section 2, "the keeper's timing stays" of section 6, "the runner keeps the timing of the round" of section 10 and the keeper's reads and moved-target check at the central executor of sections 2, 7 and 10.
- Who writes the keeper's merge commit, the hub or a session told to, is ADR-1316 D-4, which is open; where the moved-target check runs, which reads the text of a turn end, is ADR-1316 D-5, decided and built by P9b (the guest applies the hub's text rule, the hub decides, `agent_hub.movedtarget`); this section decides neither.
- Only if D-4 gives the signed merge commit to the central executor, because it needs the identity's signing key (a credential), does this protocol apply to it: the export goes up as `keeper_export` and the merged files come down as `keeper_import` (04-crypto.md §4.15f), over the archive channel of point 3.
- Until then a session keeps the keeper of today.
- Superseded in part by [ADR-1316](1316-hub-work-runs-only-on-the-hub.md) (work package P9a, #1965, decision D-4): D-4 gives the merge commit to no executor - the hub only detects and instructs, and no platform commit lands on a task branch;
  the branch keeper is gone from every runner, the conflict watch of ADR-608 tells the sessions of a conflict and the hub's auto-fix of ADR-1088 orders its fix, the keeper's migration note is the refusal text of `github.merge` (`github.migration_note`), and the transfer kinds `keeper_export` and `keeper_import` are refused (`header_invalid`); the moved-target check is P9b (D-5).

**8. Execution at the central executor (step P4 part 6, pull request #1846).**

- An operation the hub routed to a central executor with the hand-over (an entry of `central.operations` with `handover`, `boot_key`, `boot_sig`) is the executor's: it ends it and reports its result event and its steps in its own outbox (03-api.md §8.3), and the session's device only may report it `expired`.
- The executor executes only the parameters it kept from a pre-check request of exactly that operation, session and type (point 2), opened again as at the pre-check; it refuses everything else.
- Each operation it cannot run it ends once, visibly and without an `executing` step, with a content-free result event and the transition `failed`.
  The ending is `params_invalid` for a `boot_sig` that does not verify against the registering device's key in its own verified platform log, or for items that do not belong to the operation.
  It is `params_lost`, retryable, when it keeps no items of the operation's pre-check, and `upstream_error`, retryable, for an upward transfer (the archive channel of sessions is not built) and for a type it does not execute yet.
- A record in its own store (`runner.central_ended`) makes that end exactly once across a restart; the end, the result event and the transition are one transaction.
- Built in `agent_runner.central.execution`; the reconcile step `central_operations` runs it after the protocol's round, only while a valid central certificate names the installation; by the hold of section 7 step 5 no executor was certified in production when this part was built, and the owner's approval of 2026-12-21 ended that hold (pull request #1962, central-executor.md section 2).
- No type is executed yet, and this part names why.
  The execution of a type through the session device's own executors (reused, never copied, [E-67](../KONZEPT.md#e-67)) needs the task owner, whose records alone an operation may open ([E-72](../KONZEPT.md#e-72), ADR-636), from a source the executor trusts; no field of the hub's lists names the owner today.
  It also needs the `operation.params` event, whose stored form the kept parameters must equal (04-crypto.md §4.15g), and which binds the workgroup, task and session to the registering device's signature.
  The workspace types further need the archive channel of sessions in both directions (point 3).
  Until those parts follow, the workgroup, task and session of the result event are those of the hub's entry (a hub that names another workgroup gets only a content-free failure written there, which it could record as the operation's end anyway), and a result event names no `connection_of` and no `dedupe_tag`.

### 4c. Image builds of the CI controller's loop (P4, Q3)

Added 2026-12-16 (pull request #1396, question Q3 of step P4, section 7 step 5: "an amendment of its own within P4").
Amended on 2026-12-19 by the owner's decision that every GitHub function of the Agent runs under the one existing App "DFX Agent" (6080269) ([hub-only-merge-github-enforcement.md](../runbooks/hub-only-merge-github-enforcement.md)): no new App of the image builds is created.
The builds' own App named in this section is retired by the single-App work; under "DFX Agent", the App "agent CI" below, the central executor holds a key of its own, never the CI controller's copy, and narrows each installation token to Contents read and Metadata read on the rule's repository, so the builds' tokens read only the code.
The statements below that the builds' key is never that App's and can read nothing else describe the builds' own App until then.
Rule E-78 stopped the image builds of [ADR-865](865-container-images-of-branch-heads.md) on the pool device: no build rule and no registry token may be set up on a device.
This section moves them, the part of the CI controller's loop that holds a credential and stands still, off the devices.
Q3 placed the loop with its GitHub and registry calls on the central executor, and placed on the hub what [ADR-1316](1316-hub-work-runs-only-on-the-hub.md) moves there (section 2, the row of the CI controller's loop).
ADR-1316 does so for the loop's coordination: its timing, its queue and the placement of its VMs are coordination of the hub (rule E-88; ADR-1316 §2, D-3 and P11b).
So the hub runs the loop of the build rules: it reads the branch heads, queues the builds, orders the build VM on a runner device and orders the central executor's steps.
The central executor makes every call that needs a credential, on the hub's order: the download of the head, the registry's reads and writes, and the check of the image archive.
The head archive and the image archive travel over the archive channel of section 4b point 3.
The registry token and the App key are central records; the build rules are records the root signs.
The other parts of the CI controller's loop - the checks of pull requests, their statuses and check runs, the gate dispatches and the release pull requests - follow ADR-1316 P11a (open decision D-1) and P11b, and this section does not move them.
Until then they stay with the CI controller on the pool device, which takes no build rule any more (point 8).

**1. Records.**

- Two new kinds of central secret (04-crypto.md §4.15e) hold the credentials; each is authored and signed by the operator with the platform root and sealed to the device key of a central executor, like the secrets of step P3 (section 7 step 4).
- The hub stores their ciphertext and the metadata of the listing (kind, name, version, recipients) and opens none.
- `registry_token`, named by the registry host (for Docker Hub `registry-1.docker.io`): body `{secret, username, token_host}` - a token issued at the registry for the central executor, with read and write on the images of the build rules, the account it belongs to and the host of the registry's token service.
- It is never the token of a pool device: that token is not moved; where a pool device still holds one, the rollout revokes it at the registry and deletes its file once the central path has published its first image (point 9), at the latest with the strip (section 5).
- `github_app`, named by the App's slug: body `{secret, app_id}` - the private key of a GitHub App of its own for the image builds, whose only repository permissions are Contents read and Metadata read, installed only on the repositories of the build rules.
- It is never the key of the App "agent CI" of the CI controller, which can write branches, workflows and check runs (ADR-871 §10), and never a key file of a pool device: no key moves between hosts.
- `agent-hub platform secret` writes both kinds; it reads the token or the key only from standard input (`--file -`) or from a file, never from an argument, and a new version replaces the old one for every executor.
- These two kinds serve the branch rules only.
  The external image rules of point 11 (amendment of 2026-12-18, pull request #1632) take no central secret: under the DFX credentials rule their values stay on the executor's own device, in its per-device secrets socket (point 11).
- A **build rule** is no secret: the hub reads it, because it runs the loop.
- It is a record the operator signs with the platform root (`agent-hub platform build-rule`), stored in clear at the hub, appended and never changed or deleted (E-66); a new version of the same label replaces the old one, and a version with `removed` ends the rule.
- The field `task` of a rule names the repository's fixed task, as `task=` of the CI controller's `--repository` today.
- Its other fields: `label`, `repo`, `branch`, `app` (the slug of a `github_app` record), `registry` (the host of a `registry_token` record), `image`, `tag`, `cpus`, `timeout_seconds` (default 3600, from 60 to 21600) and `max_bytes` (default 8 GiB, from 1 MiB to 64 GiB), the defaults and bounds of `build_timeout_seconds` and `build_max_bytes` of today (`agent_runner.ci.repos`).
- The operator CLI refuses before it signs, the hub refuses when it stores, and the executor refuses when it is ordered: a `branch` that is `main`, `master`, `HEAD` or any ref form (in any case), a `tag` that is `latest` or has the form of a commit SHA, a `cpus` that is no size of the package catalogue (`contracts/vm/packages.json`), and a field outside its bounds.
- Across the rules in force, as ADR-865 §1 requires: a branch is named once per repository, a pair of image and tag is named once, and an image is published from one repository only; the CLI and the hub refuse a rule that breaks this, and the executor refuses every order of rules that do.
- The executor verifies the root's signature of the rule version named in every order (point 2), so the hub can neither add a rule nor change an image, a tag or a repository; a rule the root did not sign does not exist for the executor.
- The executor keeps, per label, the highest version it verified, and refuses an order of a lower version or of a label whose highest version it saw is `removed` (`rule_stale`); so the hub cannot replay a replaced or removed rule to it.

**2. The loop at the hub, the calls at the executor.**

- The hub runs the loop for every rule in force (an ADR-1316 job): each poll it reads the head of the rule's branch with its own read-only App ([ADR-1137](1137-the-hub-keeps-the-pull-requests-of-the-core-repositories.md), ADR-1316 D-2), and a read failure is shown with GitHub's error, never as a silent wait (ADR-1316 §4).
- A branch that does not exist builds nothing and is shown once until it changes.
- A new head becomes a build of the rule (`hub.central_build`, appended, never changed or deleted, E-66); a newer head replaces a waiting one that did not start (`superseded`), one build per rule runs at a time, and a running one is never cancelled for a newer head.
- Two rules of the same image whose branches stand on one commit (after a release) do not build it twice: the second waits and is judged once the first ended.
- The hub assigns each build to one central executor: the online valid central executor with the smallest device ID among those that announced `central.builds` and hold a `registry_token` and a `github_app` record of the rule's names, the rule of the measurement's election (section 7 step 3).
- It orders that executor's steps in its desired state (`central.builds[]`: the build ID, the rule's label and version with its signature, the head, the step), and the executor reports each step's end to the hub; the executor keeps no time of its own and decides no order (rule E-76).
- In the steps `judge` and `fetch` the executor first reads the head of the rule's branch itself, with an installation token of the rule's App, and refuses an order whose head is not that head (`head_moved`); so the hub cannot have another commit judged or built, and the hub records a refused order as `superseded` and judges the current head at its next poll.
- Step `judge`: the executor asks the registry, as the CI controller decides today (`publish.Publisher.state`): commit tag and channel tag name the same manifest - `unchanged`; only the commit tag exists - it moves the channel tag (`retagged`, no build); else `build`.
- Step `fetch`: the executor downloads the head's tarball from GitHub with an installation token of the rule's App, which it mints from the `github_app` record and keeps in memory only, for at most its lifetime; the tarball goes into its spool, at most 512 MiB.
- Step `publish`, once the image archive is complete (point 5).
- Right before it writes a channel tag - in the retag of `judge` and in `publish` - the executor reads the branch head once more and checks that the branch still contains the built head (equal to the current head or an ancestor of it, GitHub's comparison `identical` or `behind`).
- It also checks that the commit the channel tag names now is no newer than the built head (the built head contains it, or the tag names no commit of the branch), so the tag only moves forward along the branch.
- The executor learns that commit from the image itself: the build command writes the label `org.opencontainers.image.revision` with the head's SHA into the image's configuration, and the executor reads it from the configuration of the manifest the channel tag names.
- An image without that label, or whose label names no commit of the branch, does not hold the write back; a forged label of an earlier image can only block a write, never move the tag backward.
- When both hold, the executor writes the channel tag, so a busy branch whose head moves during every build still gets each finished image, and the next head replaces it, as ADR-865 §2 builds today.
- Otherwise - the branch no longer contains the head (it was force-pushed or reset away), or the tag already names a newer commit - the executor writes only the commit-SHA tag and reports `head_moved`, and the hub records the head as `superseded`.
- Every installation token the executor mints for these steps is narrowed at GitHub to the rule's repository and to the permission Contents read.
- A GitHub or registry call that did not answer (`unreachable`, a server error) ends no head: the executor reports it, and the hub orders the same step again at its next poll, at most five times per head, then ends it `error`.
- A head that ended with `failed` - the build's own exit, `timeout` or `oversized` - or with any other `error` is not built again until the branch has a new head; the hub shows the outcome.
- Amendment of [ADR-1774](1774-every-vm-is-self-contained-and-placed-independently.md) section 1.4 (pull request #1847): a head that ended `error` with `refused` (the fourth placement of its build was refused before a VM existed, each earlier one refused or lost) is judged again at the next poll, like `executor_lost`, because its last placement ran nothing.
- The operator has the hub judge the current head of a rule again by signing a new version of the rule with the same fields (`agent-hub platform build-rule`), for example after an outage of the registry on a branch that moves only with a release.

**3. The hub orders the build VM.**

- Once the executor fetched the head, the hub places the build VM like every VM it hands out: on a runner device of the platform that announced `ci.central_build`, runs the minimum runner version ([E-89](../KONZEPT.md#e-89)) and has room for the cores (`agent_hub.scheduler.load`), never on a central executor or a device of an organization.
- It names the build in that device's desired state (`central_builds[]`: the build ID, the head's commit SHA, the executor, its channel, the rule's fixed task, the cores, the time limit and the size limit of the rule) - no repository, branch, image or tag.
- The order also names the fixed task's organization, workgroup and newest main session (added by pull request #1461), so the device checks and ends the build by that organization's credit and bills its CI VM to that session, as a build of ADR-865 §2 belongs to the fixed task and its session.
- A build whose fixed task the hub no longer holds or that has no main session is not placed (a placed one stops) and ends `error` with the reason `no_owner`, judged again on a new head or a re-signed rule like every `error`.
- No device with room: the build waits at the hub and is placed once a device has room.
- The build VM belongs to the rule's fixed task, as in ADR-865 §2 and §3: the hub attributes and bills it to that task's organization with the `ci.job` audit rows of today, and the organization's credit ends a build there as it ends one today; the order to the device names the task, never the repository.
- The device runs the platform's fixed build command (`agent_runner.ci.build.command`) in a fresh CI VM of scope `ci`, as its CI area runs a build today: no credential enters the VM, base images are pulled anonymously, and the VM writes an OCI archive and nothing else.
- It applies only the limits of the order and reports to the hub `started`, then `built` with the size and SHA-256 of the archive, or `failed` with its reason (the build's exit, `timeout`, `oversized`).
- Amendment of ADR-1774 section 1.4 (pull request #1847): a device that refused the build's VM before it existed reports `failed` with `refused` and the placement it was ordered, only to a hub whose order names `replace_refused`.
- The hub then places just that VM again on another eligible device and keeps every device that refused the head out of its placements for its refusal hold (`AGENT_HUB_REFUSAL_HOLD_SECONDS`, at least two intervals of the loop).
- A build the hub no longer orders on the device is cancelled there and its VM deleted; its `ci.job` row ends `failed` with the reason `withdrawn`, its duration and the VM it had, and the device reports nothing more, because the hub moved the placement on already.
- A build whose device goes offline before it reported `failed` or before the executor confirmed the complete upload of the image archive is `lost`, which the hub decides by its presence rule; the hub then places it again on another device, at most three times per head, and the executor gives the head archive to the new placement.
- A head is so placed at most four times in all; after the fourth loss it ends `error` with the reason `lost`.
- Amendment of ADR-1774 section 1.4 (pull request #1847): the bound of four placements holds per build; a refused placement counts, and after the fourth one the build ends `error` with `refused` and its head is judged again, so a head may get further builds.
- A build whose central executor goes offline or is no valid central executor any more, by the hub's presence rule or its certificate, ends `error` with the reason `executor_lost`; unlike every other `error`, the hub judges the same head again at its next poll with another executor, from the step `judge`, so the rule does not stall.
- Amendment of ADR-1774 section 1.4 (pull request #1847): `error` with `refused` is judged again in the same way.
- Every such end is shown by the hub with its reason; no build waits without a state the hub decided (rule E-76).
- The device decides nothing about a build: what, when and where come from the hub, and a build it cannot carry out fails visibly (rule E-76).

**4. The archives over the archive channel.**

- The head archive goes down and the image archive goes up over the executor's archive channel of section 4b point 3 (its TLS front, the address the executor reports in `central_channel` and the hub names), never through the hub.
- Both take the chunked form of 04-crypto.md §4.15f with the kinds `ci_head` and `ci_image`, bound to the build ID and its placement in place of an operation and a session.
- The head archive is sealed to the device key of the device the hub placed the build on, and the executor signs each part (`archive-channel`); the image archive is sealed to the executor's device key, and the device signs each request with its device key.
- The executor gives the head archive only to the device of the build's current placement and takes the image archive only from it, by the placement in its own desired state; the device takes the head archive only from the executor the hub named, checked against its own verified platform log.
- Bounds: the head archive at most 512 MiB, the image archive at most the rule's `max_bytes`, parts of at most 1 MiB in order, one transfer per build, placement and direction.
- The device reads the head in plaintext to build it, as it reads every head it tests today: that is code, no credential (E-62), and the hub holds no copy of it (E-67).
- The executor's spool holds at most one head archive and one image archive per rule; it removes both once the head's outcome is reported to the hub, and at its start every file of a build the hub no longer orders.

**5. Check and push at the executor.**

- On the complete image archive the executor runs the checks of `publish.check_archive` before any push: only the OCI layout, every blob of its digest, one manifest, `linux/arm64`, and the size and SHA-256 the device reported.
- It pushes with the `registry_token` record as the CI controller does today (`publish.Publisher.publish`): the blobs the registry lacks, the manifest under the commit SHA, the confirmation, then the channel tag; the bearer token of the registry's token service stays in memory.
- The executor writes no tag but the commit SHA and the channel tags of the signed rules of that image, and never `latest`.
- The token itself can write every tag of the image repository: the registry offers no token narrower than a repository; that is a residual of section 8.
- It reports the outcome to the hub (`published`, `retagged`, `unchanged`, `failed`, `error`, with `superseded` and `lost` decided by the hub), and the hub writes an audit row with the build ID; log lines and metrics name the rule's label, never the token.
- The DEV and STG hosts follow their channel tags by themselves, so a new head of the branch reaches its environment without a further step.
- The commit status `agent/image` of ADR-865 §4 is not written any more: statuses are coordination, which goes to the hub with ADR-1316 P11a (open decision D-1); until then the hub shows the outcome of each head.

**6. ADR-1316 D-6 for image builds.**

- This section narrows ADR-1316 D-6 ("An image build pushes the same way, with a registry token per job") for image builds: the build VM receives no registry token and no GitHub token; the central executor fetches the code and pushes.
- Reason: the registry issues no token narrower than the image repository, so a token in a build VM - on a runner device, whose host controls the VM (section 8) - could write every tag, also one production follows.
- The checks of pull requests keep D-6 as decided.

**7. Hub, records and new names.**

- Reused: `publish.check_archive` and `publish.Publisher` (state, retag, publish), `agent_runner.ci.build.command`, `agent_hub.scheduler.load`, the central secrets of 04-crypto.md §4.15e, the archive channel of section 4b point 3 with `central_channel`, and the chunked form of 04-crypto.md §4.15f.
- New: the secret kinds `registry_token` and `github_app`, the signed build rule with `agent-hub platform build-rule`, `hub.central_build`, the executor's steps in `central.builds[]`, the device's `central_builds[]`, the features `central.builds` and `ci.central_build`, the transfer kinds `ci_head` and `ci_image`.
- New as well: the GitHub App of the image builds (Contents read and Metadata read only) and the label `org.opencontainers.image.revision` of the build command.
- New as well: the refusals `build_rule_central`, `head_moved` and `rule_stale`, the reason `executor_lost`, and the warning `ci.build_rules_ignored`.
- The routes and their bounds are fixed in 03-api.md with the code; every call of them answers within 100 ms ([E-87](../KONZEPT.md#e-87)).

**8. The CI controller on the pool device and its runbook.**

- `agent-ci install` refuses `build=` and `agent-ci registry set` is refused (`build_rule_central`); a configuration that still names build rules or registries starts with the warning `ci.build_rules_ignored` and builds nothing.
- The runbook [ci-controller.md](../runbooks/ci-controller.md) section "Build rule" points to the central steps and keeps only the strip check of the registry files (section 6).
- [central-executor.md](../runbooks/central-executor.md) gets a section of its own for the image builds: the release order, the records and the rules with standard input for every secret, the check, and a way back for each step.

**9. Rollout and way back.**

- Release order: the hub first, then the runner devices (they announce `ci.central_build`), then the central executor.
- Once the central path has published the first image of each rule, a registry token still held by a pool device is revoked at the registry and its file deleted (the strip check of [ci-controller.md](../runbooks/ci-controller.md)).
- The executor announces `central.builds` only while its archive channel is set up; the hub orders no build step without such an executor (amended 2026-12-28, point 12: a setting of its own is no condition any more).
- The hub's read App must be installed on the repository of every rule; a rule whose head it cannot read is shown with GitHub's error and builds nothing.
- Nothing is built before the root signed a build rule; the records are the operator's steps, one per command, each with its way back.
- Way back of a rule: `agent-hub platform build-rule --remove`; the hub starts no build of it any more, and the channel tag stays on the last image pushed.
- Way back of the token or the key: a new version with `--remove`, and the token or the key revoked at the registry or at GitHub.
- Way back of the whole step: the hub's feature switch `central_builds` off (amended 2026-12-28 and 2026-12-29, point 12); the hub orders no new build any more and finishes those that run, and the archive channel of section 4b stays as it is.
- This step needs the archive channel of section 4b point 3 and the report `central_channel`; until both are built, no build is ordered.

**10. The archive channel of the image builds (amendment of 2026-12-18, pull request #1632).**

- The transport of D-538-6 is built for the kinds `ci_head` and `ci_image` (`agent_runner.central.archive`, 03-api.md §4.16a "The archive channel"): the executor's own TLS front on `ARCHIVE_LISTEN` with the certificate and key of `ARCHIVE_TLS`, at the URL `ARCHIVE_URL` it reports in `central_channel`.
- The executor serves `ci_head` only to the device of the build's current placement while it builds and takes `ci_image` only from it while it uploads, by the placement in its own desired state; the device names the build's placement, and the executor refuses another (`not_placed`).
- Every request is signed by the device's key (label `archive-request`) and checked against the executor's verified platform log; every answer is signed by the executor's key (`central-answer-sig` of kind `key` for an opening, `archive-channel` for a part), and the device checks it against the executor its verified platform log and a central certificate confirm.
- The parts are sealed and opened one at a time under the transfer's key (04-crypto.md §4.15f), at most 1 MiB of plaintext each, in order; the whole is checked against the descriptor after the last part, and an image archive is renamed to its final name only then, so a step never takes a partial archive.
- Bounds as point 4: the head archive at most 512 MiB, the image archive at most the rule's `max_bytes` and of exactly the size and SHA-256 the device reported to the hub, one transfer per build, placement and direction at a time (a new opening replaces the older one).
- It fails closed until provisioned: `channel_ready` is true only with `ARCHIVE_URL`, `ARCHIVE_LISTEN` and `ARCHIVE_TLS` set and the TLS material loading, so an executor without them announces no `central.builds` and the hub orders nothing (point 9).
- Every runner device announces `ci.central_build` (since 2026-12-30, ADR-1316 P11b; before, only one with a CI area); the hub places a build only for a root-signed rule and an executor that serves.
- Not built: the archives of the handed-over sessions of section 4b (checkout, bundle, merge_base, commit snapshot, workspace listing, large results, the keeper's kinds); they take the same transport once the hand-over is built, and until then no session is handed over (section 4b point 1).

**11. External image rules (amendment of 2026-12-18, pull request #1632).**

- Some images are a third party's source built from a recipe of an own repository and consumed pinned by digest (the issue of the task: a server of a vendor's SDK at a fixed tag); a branch rule fits them neither in what it builds (the root `Dockerfile` of the head) nor in what it writes (a moving channel tag).
- A build rule with `kind` `external` builds them; the branch rule stays unchanged and the default (a rule without `kind`).
- Its fields: those of a branch rule without `tag`, plus `path` (the recipe directory with `Dockerfile` and `build.conf`), `sources` (the signed allowlist of the source git URLs), `fail_on` (the lowest severity of a scan finding that refuses the image, default `critical`) and `credentials` (where its credentials are read, below); 04-crypto.md §4.15i.
- **Credentials** (the operator's credentials policy): the registry token and its account, the image signing key and the private key of the builds' App come only from the secrets socket of the central executor's own device.
- That socket is DFX's per-device mechanism of the operator's per-device secrets repository (`secrets/README.md`): one age file per value, encrypted for exactly one recipient, the attested YubiKey of that device (`secrets/devices/<device>/`: `device.conf`, `recipient.txt`, `attestation/`).
  A daemon of the device (on its Macs a launchd LaunchDaemon, `serve.sh`) decrypts them per connection and serves them as `NAME=value` lines on a Unix socket, plaintext only in memory.
- The rule's `credentials` are `{source: "socket", app_id, token_host, registry_token, registry_username, signing_key, app_key}`: the source, the App's numeric ID, the registry's token host and the names of the four values on that socket; the rule names no value.
- The executor reads them at each step from the socket of its setting `BUILD_CREDENTIALS_SOCKET` (unset by default) into memory only, never to disk, never into a log line (`agent_runner.central.credsocket`); the keys travel as the base64 of their PEM text in one line.
- It refuses the step, fail closed and before anything is read, built or written:
  - `credential_socket_unavailable`: the setting is unset, or the socket is missing, no socket, of another owner, open to group or others, in a directory others may write, does not answer completely in time or answers nothing;
  - `credential_socket_invalid`: the answer is out of form, names a value twice, or a value is out of its form;
  - `credential_missing`: a named value is missing or empty.
- It never falls back to a central secret: no value of an external rule is ever held by the hub (not even sealed), the Vault or a GitHub secret, and the executor's central records refuse an external rule.
- The hub needs no record for it either: an external rule's `app` and `registry` name the App's slug and the registry host, no central secret.
  An executor announces `central.builds.socket` next to `central.builds` only while its socket is set and passes the checks above (`buildrun.socket_ready`); that announcement is the hub's one signal to start an external rule's `judge` there, while a branch rule still needs an executor that holds its two records.
  Without such an executor the build waits with the reason `no_socket_executor`, shown once (`agent_hub.centralbuilds.store.executor_for`).
- **Gap** (2026-12-18): the central executor's device, the hub host (D-538-2), has no entry `secrets/devices/<device>` in the operator's per-device secrets repository (no attested YubiKey recipient), no age ciphertexts of these four values and no secrets socket or daemon.
  So nothing of an external rule can be built or published until an admin enrolls it (central-executor.md section 9a).
- `build.conf` holds `REPO`, `TAG`, `COMMIT` (40 hex), `REVISION` and `IMAGE`, read as text and never sourced.
- Before the build the executor checks: `REPO` on the signed allowlist, `IMAGE` the rule's image, `TAG` resolving peeled to `COMMIT` on the source remote, every image the Dockerfile builds on or copies from pinned by `@sha256:` digest or an earlier stage, and every cargo build `--locked`.
- It fetches the source at `COMMIT` anonymously, checks the checked-out commit, and sends the source and the recipe as the head archive.
- The images a Dockerfile builds on or copies from are those of `FROM`, `COPY --from`, `ADD --from`, `RUN --mount=...,from=` and the frontend BuildKit runs; any of them unpinned is `from_unpinned`.
- The frontend is found as BuildKit v0.29.0 finds it (`parser.DetectSyntax`): after a leading BOM and a first `#!` line, a `syntax` directive with the prefix `#`, else `//`, else the `syntax` of a JSON object document.
- A Dockerfile that is a JSON object, or has no `FROM`, is no recipe (`build_conf_invalid`).
- Nor is one whose `escape` directive names another character than `\`, found wherever BuildKit reads directives (`#` or `//`, after a first `#!` line too): BuildKit would continue lines with it, and the checks join lines at `\` only.
- The checks read the instructions as BuildKit v0.29.0's parser reads them (`external.instructions`, `builder_flags`).
  Lines split at a line feed only, and every trailing carriage return is dropped before the continuation is looked for (`trimNewline`); a comment line or a line of space only inside a continuation is skipped; a `\` that is escaped itself is no continuation; the instruction word splits at `[\t\v\f\r ]`; each flag is read byte by byte with its quotes and escapes.
  A differential test against the compiled parser found no image it reads that the checks miss.
- `ONBUILD` (an instruction inside another) and a heredoc of `RUN`, `COPY` or `ADD` (lines that are no instructions) are no recipe either (`build_conf_invalid`).
- The build VM, without any credential, builds `--file recipe/Dockerfile` on the source with `--platform linux/arm64` and the labels source, version and revision (`REPO`, `TAG`, `COMMIT`), and writes an SPDX SBOM (`syft`) and a vulnerability scan of it (`grype`), both pinned by version and SHA-256, into the OCI archive (`agent_runner.ci.build.external_command`).
- The executor refuses, all fail closed: a configuration user that is not a numeric uid other than 0 with an optional numeric gid (`10001:10001`), so also every name, whose uid the image's own `/etc/passwd` decides; another architecture (`publish.check_archive`); a revision, version or source label other than the values; a missing SBOM or scan; a finding of `fail_on` or above.
- It pushes by digest, signs the digest with the socket's signing key (an ECDSA P-256 key, the simple signing form `cosign verify --key` checks, `agent_runner.ci.signing`), reads the signature and the digest back and verifies them, and only then writes the revision tag `<TAG>-<sha8>-r<REVISION>`, never `latest` and never again with another digest (`revision_tag_bound`).
- It reports the digest and the tag with `published`; the hub keeps them on the row, in the audit row `central_build.state` and in `published` of `GET /v1/platform/build-rules`, so a consumer pins exactly that digest and promotes it unchanged; nothing is built again per environment.
- A head whose revision tag exists is `unchanged`: a recipe change builds only with a new `REVISION` (or `TAG` and `COMMIT`).
- Residual (section 8): the SBOM and the scan come from the build VM on a runner device, whose host could forge them as it could forge the image itself; the signature names what the executor checked, not what a compromised device built.
- Release order: the hub (migration `20261218133619_central_build_external`), the runner devices, the central executor; the operator's steps are central-executor.md sections 9 (step 6), 9a (the device's enrollment in the operator's per-device secrets repository) and 10, each with its way back.

**12. One switch at the hub (amendment of 2026-12-28, pull request #4027).**

- The hub's feature switch `central_builds` (`src/agent_hub/features.json`, [ADR-906](906-work-management.md) section 11) is the one control of the image builds of this section, branch rules and external rules alike; a pull request that changes its line switches them in an environment.
- Reason: a setting in the runner configuration of the hub host is changed by hand on that host, is seen by nobody else and lets a device decide what the hub decides (rule E-76).
- On: the builds run as points 1 to 11 describe.
- Off: the hub orders no new build (amended 2026-12-29, below).
- Off, everything else stays: the build rules and the central secrets are signed, stored and listed, and the executor reads the rules in `central.build_rules`, so an environment is prepared before its switch is on.
- The executor's own setting of point 9 (`CENTRAL_BUILDS`) is retired: the runner reads it no more, accepts a left-over value on every device and names it once at its start (`config_ignored`, `decided_by_hub`), so an old configuration starts as before and nothing has to be changed on a host first.
- The executor announces `central.builds` by its archive channel alone, which says what it can do and not what it shall do.

Amendment of 2026-12-29 (pull request #4141): off ends the ordering and never a build that runs.

- As #4027 built it, off also emptied `central.builds` and `central_builds`, closed the two report routes (`404`), stopped the whole job and left the builds out of the occupancy, so a build that ran at that moment was cut off.
- Reason for the change: cutting it off lost work and left states nothing repaired.
  A device could delete an image its executor still waited for, and the hub never listed the digest of an external image that was published while the switch went off.
- Off, the job `centralbuilds.loop` reads no branch head, makes no build for one and starts no waiting build, which stays `waiting`.
- Off, a build that runs already (`judge`, `fetch`, `placing`, `building`, `upload`, `publish`) is finished, as a newer head never cancels a running build (point 2).
  Its losses, retries and placement are decided, its orders stand in the desired state, both report routes take its reports, its image is published, and it counts in the occupancy of its device ([ADR-1452](1452-all-work-symmetric-across-eligible-runners.md)).
- With nothing running, the job only asks whether a build runs: one read of the rules and one of each rule's newest row.
- On again, the next pass judges the current heads and starts the waiting builds.
- In both positions the job also decides the kept builds while no rule is in force: a lost one is found, and a waiting one of a removed rule ends `superseded` once the switch is on.

### 5. Migration of existing data

- `claude_subscription` and GitHub identity records keep their IDs, bodies and owners.
  The central executor opens them
  through the platform key exactly as a platform device does today (ADR-470 §3): the `CK` sealed for the platform key
  by today's platform devices is valid for the central executor once it holds the epoch.
- Operator token files: the operator logs each subscription in once as a further subscription with `use: pool`, which gives it its mail address.
  A token file is no subscription since 2026-12-27 (section 5a).
  The operator deletes the files; the platform deletes none ([operator-subscriptions.md](../runbooks/operator-subscriptions.md) section 4).
- Operator GitHub token, OpenRouter key and management key: imported once with the operator CLI as records (section 2).
- Before the strip (step P5 of section 7) no new secret is sealed for a platform key the runner devices hold (they
  stay W2 recipients of the `cred` scopes until the recipient rule of P6, whose rotations of every person's `CK` and
  of every organization's `cred` scope close that).
  No device is
  decertified for it: a decertification would need a new invitation and enrollment per runner device (04-crypto.md
  §4.8), would mark every organization of the device `rotation_pending` (ADR-471 §6) and would make every reader drop
  each `CK` a runner device sealed (ADR-470 §3).
  Instead P5 adds a second key family next to the platform key of
  ADR-470, the **central platform key**:
  - **Derivation and certificate.**
    `PKC_e = HKDF(root_seed, info = P‖"central-platform-key\0"‖ascii(e))`, its X25519
    key `HKDF(PKC_e, info = P‖"central-platform-kem")`, published in a root-signed certificate
    `{cert: {epoch, kem, seq, v: 1}, sig}` under `P‖"central-key-cert\0"` - like the platform-key certificate an object
    outside the platform log.
    The epoch follows the rule of ADR-470 §2 unchanged (one more than the device
    decertifications of the operator's verified platform log), so a decertified central executor never gets the next
    epoch, and the usable rule of ADR-470 §3 applies to it unchanged.
  - **Recipients.**
    The operator CLI and every central executor that holds an epoch wrap it (`P‖"central-wrap\0"`)
    only for devices the verified platform log certifies now **and** a valid central certificate names (section 1; the
    wrapper checks the root signature); a recipient takes such a wrap only from the root or from such a device.
    A hub
    that hides a central certificate can only withhold wraps (denial); it cannot make anybody wrap for a device the
    root did not name.
  - **Invariant.**
    A runner device never holds any epoch of this family: code of earlier releases knows neither its
    labels nor its certificate, and code that knows it wraps only for devices a central certificate names, which never
    names a runner device.
    So the order of the release does not matter, and no epoch number of the platform key that
    runner devices held is ever reused for new secrets: the families are separate keys.
  - **`CK` for it.**
    A person's `CK` is sealed to the newest usable central epoch (`P‖"central-cred\0"`, bound as in
    ADR-470 §3) by every certified platform device that holds the `CK` from its own source, exactly as ADR-470 §3
    seals it for the platform key: the central executor itself (it joins every organization with platform access,
    section 4a) and, until the strip, the runner devices, which hold these `CK` anyway (open deviation until P6);
    sealing to a public key gives the sealer nothing it did not hold.
    The person's browser and agent tool seal it as
    soon as ADR-470 §6 b is built.
    Nothing is decertified, so no reader drops a `CK`.
  - **Use.**
    From P5 on every new secret sealed "for the platform key" (records of operator secrets, new subscriptions
    and identities of section 2) is sealed for the central family; the operator CLI re-seals the operator secrets
    imported since P3 under the central executors' device keys (section 1) for it, and the hub drops those copies.
    **From P5 on nobody seals a `CK` for
    an epoch of the platform key of ADR-470 any more** - not the runner devices (the desired state of P1 says so), not
    the central executor and not a client: the sealing rule of ADR-470 §3 then applies to the central family only.
  - The platform key of ADR-470 stays for reading only - for the runner devices until the strip (P6), for the central
    executor until the central family covers every `CK` it read through it; then it drops it.
    Running sessions are not
    affected: model access runs through the relay since P3, the operations through the central executor since P4, and
    no device loses its certification.
- **Nothing credential-related stays addressed to a runner device's key.**
  A stripped runner device stays a certified
  platform device with the same device key, so deleting its own store rows is not enough.
  With the release of P6
  (rules in force before the first device is stripped, and only once every VM of every runner device of the platform
  runs a guest of P3 or later - the hub's figures of the guest stands show it -, because these rules end the old
  path of section 4 on every runner device at once, not only on the device stripped next):
  - **Recipients.**
    Among platform devices, only a device named in a valid central certificate is a recipient of the
    `cred` scope under W2 ([04-crypto.md](../spec/04-crypto.md) §6.3) and of any platform-key wrap (ADR-470 §2, the
    central family of this section).
    Wrappers apply this (the root signature of the central certificate checked by
    the wrapper), recipients re-check it, and the hub refuses such a wrap for any other platform device under W3.
    Devices of an organization are the recorded exception of section 6 until D-538-1 is decided.
  - **Hub.**
    The hub deletes every `cred` wrap and platform-key wrap (`platform_key_wrap`) addressed to a platform
    device without a central certificate, deletes the sealed `CK` rows (`platform_cred_wrap`, sealed to an epoch's
    `kem`, not to a device) of every epoch of the platform key of ADR-470 once the central family holds a row for the
    same `CK`, and refuses the credential reads (`GET /v1/device/credentials`, ADR-470 §4) and credential change
    notices of a platform device without a central certificate.
    None of this is what keeps a new secret from a runner
    device: the recipient rule and the end of sealing for ADR-470 epochs (above) do that without the hub.
  - **`CK` rotation.**
    Every `CK` that existed before the strip was readable by every runner device (each held the
    epochs of ADR-470 it was sealed for), so the rotation does not depend on any list: the release of P6 of the web
    client and of the agent tool rotates the person's `CK` once, unconditionally, at the next unlock or start, and
    re-encrypts the person's credential records under the new epoch, as 04-crypto.md §5.10 does when a device stops
    being eligible; a mark sealed in the person's own data records that it is done, so another browser of the person
    does not repeat it.
    The new `CK` is wrapped only for the recipients above and sealed only for the central family.
    P6 counts as done for a person when that rotation is done; the operator's view of the open rotations in the
    runbook comes from the hub and is a view only.
  - **Company records.**
    The `cred` scope of an organization (04-crypto.md §4.4, KM-35: company GitHub identities with
    their signing keys, the GitHub App key of ADR-681, the operator's GitHub identity of section 2) has the devices
    assigned to the organization as readers, and under ADR-471 every runner device of the platform was one.
    With the
    release of P6 the browser or agent tool of an admin of each organization with platform access rotates that scope
    once - a new epoch wrapped only for the recipients above - and writes every company record again under it, as
    04-crypto.md §5.10 does when a device stops being eligible; the same release decides it from the root-signed
    central certificates and the verified log, not from a list of the hub.
    P6 counts as done for an organization when
    that rotation is done.
  - **Operator's secrets re-issued.**
    A rotation re-encrypts the same token values, and the runner devices read the
    operator's secrets in plaintext (files, operations).
    So the strip re-issues each at its provider and revokes the old
    one: a new OpenRouter key and management key, a new operator GitHub token, a new login of every operator
    subscription (the old token revoked) with a new password of its mailbox first, so a copied password cannot log it
    in again, a new MDM credential, a new private key of the GitHub App "agent CI" (the old key deleted at GitHub)
    and a new registry token of the CI controller's image builds (the old one revoked at the registry);
    the new values exist only as records of the central family.
    P6 counts as done when they are re-issued.
    Amended 2026-12-16 (pull request #1396): the registry token of the image builds at the central executor is a new value of section 4c point 1, issued with P4, so P6 only revokes the token a pool device still holds, where the rollout of section 4c point 9 has not done so already.
    The image builds read GitHub with an App of their own, whose key is a new central record of section 4c point 1; the re-issue of the key of the App "agent CI" above stays as it is.
  - **Long-lived secrets of persons and organizations** that runner devices opened in plaintext are not re-issued by
    the platform; each stays a residual (section 8) with its remedy, which the P6 release names to the owner in the
    web: a person's or company's commit signing key (a new key, the old one removed at GitHub), an organization's
    GitHub App private key of ADR-681 (a new key, the old one deleted at GitHub), a person's GitHub token and
    subscription tokens (connect or log in again), the password of every mailbox record - a subscription's own mailbox
    (ADR-100) and a mailbox released for `mail.find` and `mailbox.check` (ADR-099) - (change it at the mail provider
    and update the record), a person's Anthropic API key `anthropic_api_key` (a new key at the provider, the old one
    revoked there), a person's KAS login `kas` of [ADR-418](418-subscription-mailboxes-from-kas.md) (a new KAS password
    at the mail provider and the record updated), the `dfx.debug` sign-in (a new sign-in) and the key pair of every
    hosted orchestrator whose state a runner device read (a new pairing of the orchestrator, the old agent revoked,
    [ADR-320](320-hosted-orchestrator.md)).
  - Residual: until a person's or an organization's rotation is done, a runner device that copied that `CK` or that
    `cred` key before the strip can open the records sealed under it with its copy (section 8).
    No new secret is sealed
    for a platform key it holds (from P5) or for a `CK` or `cred` epoch created after the recipient rule; but until a
    person's one-time `CK` rotation the central executor's renewals seal that person's new refresh tokens under the
    current `CK` epoch (ADR-092 §2, "under the newest `CK` epoch"), which a runner device copied, and a company record
    written before the organization's rotation is sealed under the `cred` epoch it copied.
    Both are part of this
    residual and end with that rotation.

### 5a. Token files are no subscriptions (amendment of 2026-12-27)

**Rule.**
An entry that counts as a subscription always has a mail address, for every kind of subscription and every source.

**Reason.**
The address says whose account an entry is: without it two entries of one account cannot be told from two accounts, nobody can be asked to log it in again, and a figure over all subscriptions counts what nobody can name.
A token file holds one access token and a label, so it can never have an address; no change of its format gives it one, because the login that knows the address happens outside the platform.
Its replacement exists and works: the further subscription with `use: pool` is logged in, renewed and measured centrally.

**The hub.**
- It lists, counts, places on, orders and notifies about no token file, and stores no reading of one.
- The item `operator_quota` of an older runner is accepted and dropped; a device of an organization that sends one is refused as before.
- A session whose current order is on a token file is decided again by the normal walk within the periodic review (at most 60 s).
- `GET /v1/orgs/{org}/quotas` keeps `operator.granted`; `operator.subscriptions` is always empty.

**The runner.**
- It reads, measures and reports no token file, provisions no session from one and deletes none.
- `OPERATOR_SUBSCRIPTION_DIR` and `OPERATOR_SUBSCRIPTION_ORGS` are retired names on every device: no value stops the daemon.
  At the start it logs `config_ignored` with the name and the reason `replaced_by_further_subscription_use_pool`; `doctor` warns `token_files_ignored` in the check `operator_subscriptions`.
- An order for a token file, which only an older hub gives, is refused as `missing`, and the hub decides again.
- A session still bound to a token file loses that access at its gateway at once and gets a new order.
- The organizations of the pool come from `org_operator_subscriptions` of the verified platform log alone; the list in the environment grants nothing.

**What stays as history.**
- `hub.operator_sample` keeps what was measured until its retention of 90 days ends, each pruned row with its copy in `hub.row_history`.
- `hub.operator_quota` is emptied by the migration `20261227165119_no_token_files`, each row with its copy in `hub.row_history`.
  The prepared figures `hub.operator_course`, `operator_newest`, `operator_step_gap` and `operator_step` are emptied without a copy, because they derive from the samples (rule E-66).
  The empty tables stay for a rollback to the hub code before.
- The decisions, observations and limits on token files, the use counted with the origin `operator`, the events and the audit stay as they are; an answer about an old decision still names its source `file`.

**Rejected.**
- A mail address written beside the token file: nothing checks it against the account, and the secret would still lie on a device's disk (rule E-50).
- Reading the files on until the strip: the lists would go on counting entries that break the rule.

There is no feature switch: the rule holds wherever the release runs.

### 6. Settings, programs and checks of a runner device after the strip

- Refused with `config_invalid <NAME>`: `OPENROUTER_KEY_FILE`, `OPENROUTER_MANAGEMENT_KEY_FILE`,
  `OPERATOR_GITHUB_TOKEN_FILE`, `OPERATOR_GITHUB_USERS`,
  `OPERATOR_GITHUB_ORG`, `LOGIN_ARGV`, `SUBSCRIPTION_LOGIN_ARGV`, `LOGIN_AUTOMATION`, `LOGIN_SANDBOX`,
  `CLAUDE_TOKEN_URL`, `CLAUDE_OAUTH_CLIENT_ID`, `ANTHROPIC_USAGE_URL`, `GITHUB_CLIENT_ID`, `GITHUB_OAUTH_CLIENT_ID`,
  `GITHUB_APP_SLUG`, `DFX_KEY_MAX_HEADROOM_USD`, `DFX_KEY_MAX_PER_ORG`, `DFX_KEY_MAX_KEYS`,
  `DFX_KEY_MAX_USD_PER_DAY`, `MODEL_UPSTREAM_ANTHROPIC`,
  `MODEL_UPSTREAM_OPENROUTER`, `GITHUB_API_URL`, `GITHUB_WEB_URL`, `MAC_MDM_COMMAND` (after P3 and P4 the runner calls
  no provider, no GitHub API and no MDM).
  They become settings of the central executor.
  `OPERATOR_SUBSCRIPTION_DIR` and `OPERATOR_SUBSCRIPTION_ORGS` are not refused: they are ignored with a log line since 2026-12-27 and become settings of nothing (section 5a).
- **Devices of an organization** (a customer's own hardware, including the own Mac of ADR-074) are a recorded
  exception until open decision D-538-1 is taken: the rule E-62 covers them as well, but how a customer's credentials
  reach central work without handing that customer's keys to DFX's central executor (section 4a) is the owner's
  decision.
  Until then they keep the `cred` wraps they receive with the consent of ADR-060, the credential functions
  they run today (their model provisioning, section 3, and the operations and device requests of section 4 for their
  own sessions) and the host programs these need; the deletions, refused settings and removals below and the failure
  of `hardware_only` apply to platform devices only, and on a device of an organization `hardware_only` keeps warning.
  The exception is an open deviation in [KONZEPT part D](../KONZEPT.md#d-offen) and ends with the decision.
- **Registry token of the CI controller** (**withdrawn 2026-12-11 by rule [E-78](../KONZEPT.md#e-78)**: no token is set
  up on a device any more; what follows only describes what is built until P4; recorded as an exception by the order of the task owner of 2026-12-09, in translation:
  "registry token scoped to the image repository, kept on the controller device, never available to PR checks").
  The
  CI controller `agent-ci` on a pool device may hold one registry token per registry host, with which it publishes the
  container images of the heads of configured branches that its CI VMs build (`develop` and `staging`, never
  production).
  Bounds, each one a condition of the exception:
  - the token is limited at the registry to the image repositories the controller's build rules name, with read and
    write only;
  - it lies only in a file of the controller's own account below its base (`<base>/registry/`, the file 0600, its
    directory 0700); the configuration names the file, never the token;
  - it is written only by `agent-ci registry set`, which an operator runs as root: it reads the token from standard
    input (never from an argument), checks it once at the registry's token service for the build rules' images and
    writes the file;
  - apart from that command only the controller process reads it, only for the registry calls of its build rules'
    images - reading the manifests of their tags, uploading the blobs, writing the commit tag and the channel tag -
    and keeps the short-lived bearer token the registry's token service gives it in memory only;
  - it never enters a VM (the build VM writes an image archive and gets no credential; check VMs of pull requests get
    nothing of it), the runner's account can read neither the file nor the controller's memory, no pull request,
    check or definition can name a registry, an image or a tag, and no audit row, metric or log line names the token;
  - no build rule may name `main` or `master`.
    It ends with package P4: the central executor holds the token and makes the registry calls (section 2, the row of
    the registry token), and the pool device only builds the archive.
    Amended 2026-12-16 (pull request #1396): the token at the central executor is a new one issued for it, never the pool device's; the hub runs the loop and orders the build VM on any runner device, and the pool device builds nothing (section 4c).
    Its residual is named in section 8.
    With the strip P6 the file is deleted and the token is
    re-issued at the registry (section 5).
    Amended 2026-12-16 (pull request #1396): the central executor's token is a new one of section 4c point 1, so nothing is re-issued at P6; the rollout of section 4c point 9, at the latest P6, deletes the file and revokes the token a pool device still holds.
    The exception is an open deviation in
    [KONZEPT part D](../KONZEPT.md#d-offen).
- Removed from the runner of a platform device: the `login` area, the quota, renewal and DFX key issuer tasks, the
  credential cache, the platform-key sync, the GitHub, mail and `dfx.debug` executors with credentials, the GitHub
  reads, merge and signature of the branch keeper and the moved-target check (the keeper's timing stays), the MDM client
  of the Mac controller (`mac/mdm.py` `CommandMdm`; the command `agent-runner mac devices` stays and asks the central
  executor), the GitHub part of the CI controller (`ci/github.py`, the conversion and the installation reads of
  `agent-ci setup` in `ci/setup.py`, the App key file `<base>/app.pem` and its entry `app.key_file` in the
  controller's configuration; the registry credential files `<base>/registry/` and their entries in the
  configuration), the `login`
  extra in the install profile and the download of Claude Code for the host (`install/hosttools.py`); the
  `claude-code` entry of the signed manifest of the own-device package (ADR-074), whose update removes the copy it
  installed, goes with the decision of D-538-1.
  A store migration deletes
  every row of the credential tables (`credential_cache`, `github_identity_cache`, `github_minted`,
  `subscription_cache`, `subscription_renewal`, `operator_binding`, `operator_origin`, `operator_github_user`,
  `mailbox_seen`, `access_limit`, `dfx_key`, `dfx_key_issued`, `orchestrator_state` - the last one empty already by the
  re-sealing of P4, section 2; the table of the central ciphertext of P4 stays) and the scope keys of the scopes `cred` and `platform` at
  the first start of that release.
  Two of these tables hold state that is still needed, so the strip requires them
  handled first: `subscription_renewal` must be empty - a row holds a provider's new refresh token until the hub
  confirms it (ADR-092 §2); from P2 the hub accepts such a write only from the measuring device, which is then the
  central executor, so with P2 the runner hands every pending row sealed to the central executor's key, which writes
  it to the hub, and deletes the row once the central executor confirms the write - and the
  hashes of `github_minted` are handed to the central executor with P4 (sealed to its key), so that a
  `github disconnect` after the strip still revokes at GitHub the tokens a runner device minted
  (`github/revoke.py`).
  The runbook checks both before the strip.
- `doctor` of a platform device has no `login_cli` check after the strip; until then it stays, because the login still
  runs on the device.
  On a device of an organization `login_cli` stays until D-538-1 is decided.
  The check `hardware_only` (added in P0) reports every credential setting set, every login program on the service
  `PATH`, the `login` extra and its Chromium in the runner home, every credential table of the store with a row, and a
  store that exists but cannot be read (`store:unknown`); it warns while anything is left and fails from the release of
  step P6 on.
  It cannot see a file once its setting is gone, a Chromium elsewhere, a login program outside the service
  `PATH`, the settings of a plist that cannot be read or the App key file and the registry credential files of the CI
  controller (named in the controller's own configuration, not in a runner setting): the strip procedure checks those
  by hand.
- **New runner devices before P6** (exception of the owner of 2026-12-16 to rule [E-78](../KONZEPT.md#e-78), approved with the words "do it! jetzt umsetzen!"): new runner devices of the platform are added now, before P6.
  Each has no operator secret file or setting and runs with `LOGIN_AUTOMATION=off`; everything else is as for every runner device ([runner-installation.md](../runbooks/runner-installation.md)).
  Answered on 2026-12-16 by the orchestrator under the owner's delegation of that day ("beantworte du wenn du kannst"): such a device gets exactly what every runner device gets today, so the platform key of ADR-470 and the scope keys of the scopes `platform` and `cred` only if every existing runner device has them too.
  It has no operator secret file or setting and runs with `LOGIN_AUTOMATION=off`; nothing wider.
  P6 strips them like every other runner device (section 7).
  The exception covers nothing else.

### 6a. A runner begins its scopes at the present position (added 2026-12-16, pull request #1392)

A runner device is hardware: the hub holds the events, and a device keeps only what its work needs.
Nothing has to be synced onto a device before it takes work.
Production 2026-12-16: a new platform device joined ten organizations and began reading a workgroup scope of about 11.8 million events from position 0, at about 250 events per second; the hub placed sessions on it at once, their prompts lay far beyond the device's cursor (`runner.prompts route_waiting`), and three sessions waited in `prompt_delivering` until the device was stopped.
The rule:

1. **A workgroup scope a device gets for the first time** (no cursor) begins at its present position (`agent_runner.inbox.pull`, `_begin`).
   The device asks for the events of the state kinds (`BEGIN_KINDS`: `settings.workgroup`, `task.meta`, `task.agent_name`, the whiteboard kinds) together with the scope's present position (`GET /v1/device/pull?heads=true`, both read in one snapshot).
   It hands them to their consumers through the unchanged checks (E1-E5, L10, the keys) and sets its cursor to the position, kept in `runner.inbox_start`.
   Those kinds are the latest state per object - a workgroup's settings, which may restrict rights; a task's title and agent name; the live whiteboard entries -, never the event stream of the scope.
   A begin that fails or is cut off goes on with the next pull behind the last event it handled (`runner.inbox_begin`, since pull request #2750; before, it started again from the first event); until it ends the device has no cursor for the scope and takes no other event of it.
   A workgroup scope the device gets while a pull runs is left out of that pull and begun by the next one.
   The position is the hub's (rule E-76): an answer without it (an older hub) is such a failure and never a path of the device's own; at position 0 the device pulls the scope from its start.
2. **The org scope** holds only state (profiles, the org whiteboard, the skill sources of every epoch, ADR-433 section 1) and is pulled from its start as before.
3. **What lies below the position is fetched only as something names it** (`Inbox.fetch`, the same checks and consumers, the cursor untouched).
   - A prompt the hub routes to a session: `prompts.deliver`, exactly that event by its `scope_seq`.
   - The `operation.params` of a child placed on the device: `subagents.remote`, by the operation as `ref`.
   - The `operation.result` of an original operation or of an operation the hub attests for a task that moved devices: `operations.results`, by `ref`.
   - The chat of a task for `get_task_messages`: `queries.refetch`, with the hub's `task` filter, only into memory.

   A fetch that fails is said in the log and never stands for "nothing there": a prompt is not refused, a child's request waits within its bounds, a read answers `unavailable`, a commit is not attributed (fail closed).
4. **Devices already in operation keep their cursors**: a scope with a cursor is never begun again.
   Nothing of this rule changes the signature and log checks.

The consumers and what each needs at a session start:

| Consumer | Kinds | Needs | Gets it from |
|---|---|---|---|
| `operations.settings` | `settings.workgroup` | the latest valid settings of the workgroup | the begin (state kind) |
| `skills.settings` | `settings.skills` | the latest skill source of the org and each workgroup | the org scope, pulled from its start |
| `sessions.profiles` | `org.profile`, `wg.profile`, `member.profile`, `task.meta`, `task.agent_name` | the names of the harness context | the org scope; the begin for `task.meta` and `task.agent_name` |
| `queries.read` | `prompt`, `session.output`, the whiteboard kinds, `device.profile` | the whiteboards' live entries; a task's chat on demand | the begin (whiteboards), the org scope (`device.profile`), the hub per task (`queries.refetch`) |
| `prompts.events` | `prompt` | the prompt routed to the session | exactly that event (`prompts.deliver`) |
| `operations.results` | `operation.result` | the result of an original or an attested operation | by its operation (`operations.results.fetch_named`) |
| `subagents.remote` | `operation.params`, `session.output`, `session.status` | the request and instructions of a child placed here; the outputs of a remote child | by its operation; outputs and marks come after the child was placed, through the pull |

### 7. Rollout – the central path first, the runner devices last

Running tasks keep their model access at every step: each step adds the central path next to the old one, and the old
path is removed only after every running session moved over by itself.

1. **P0** (this pull request): rule E-62, this decision, the `hardware_only` check next to `login_cli`, the runbooks
   with the strip procedure.
   No behaviour of a running device changes; nothing new is moved onto a runner device.
   *Amended 2026-12-14 (decision A, section 3, [E-78](../KONZEPT.md#e-78) addendum): the one exception to "nothing new" is the family `openai` - its records `openai_api_key` and `openai_subscription`, their opening for the direct path and the OpenAI login and renewal take the first program's paths.*
   *The owner's orchestrator chose this and reported it, with the owner's words „entscheide das selbst“, in the owner's platform-verified instruction of 14.12.2026 (10:05 UTC), bound by the four conditions of section 3; P6 removes them from the runner devices together with the first program's.*
2. **P1 hub**: central certificate, routing of device requests and operations to central executors, the
   pull-request outcome reports of central executors (section 4), a flag in the
   desired state that tells runner devices which functions are central.
   Without a central executor nothing changes.
   Built (`agent_hub.central`, hub migration `20261210111730_central_executor`; 03-api.md §4.16a, 04-crypto.md
   §4.15a): the operator command `agent-hub platform central`; a central executor takes a function once its runner
   announces it (`central.requests`, `central.operations`, `central.pull_outcomes`), and an operation goes to it only
   when the session's runner announces `central.handover` (P4), so no runner of today changes; the scheduler places no
   session on a device a central certificate names.
   Devices of an organization stay outside (section 6, D-538-1).
3. **P2 central executor live**: enrolled, certified, holds the platform key; takes `claude.login`, the checks,
   renewal and quota measurement.
   The runner devices stop electing themselves for measurement when the desired state
   says so, and hand their pending renewal rows sealed to the central executor (section 6).
   Built (code and runbook; no central executor is enrolled, certified or named by this step - that is the operator's
   step of [central-executor.md](../runbooks/central-executor.md); D-538-1 stays open, and by D-538-2 no central
   executor is installed in production before the owner names its host).
   The owner named it on 2026-12-16: the hub host (D-538-2 as changed, section 9).
   On the hub host the enrolment, the certification and the central certificate wait until the container mode of the logins of P4 is built ([central-executor.md](../runbooks/central-executor.md) §2 to §4): the container mode comes before the first certification of the hub host in production, so the hub host is never certified as a platform device that may receive sessions while it waits.
   Every central function needs a valid central certificate and no second central executor is allowed (section 1), so until then the measurement, the renewals, the hand-overs of renewals and of minted tokens, the relay and the operations of P4 that the central executor carries out (not those rule E-88 gives the hub) stay on the runner devices.
   The operator's secrets stay in their files on the runner devices, and no central secret is written before a valid central executor exists.
   This hold and its order are the decision of pull request #1448 in reply to a review finding, confirmed by the orchestrator on 2026-12-19 under the owner's standing rule.
   The container mode is built since pull request #1860, which keeps the hold until the proposal of section 2 is confirmed and a person has approved its activation on the hub host (central-executor.md §2).
   The confirmation is the orchestrator's of 2026-12-19; the owner gave the approval of the activation on 2026-12-21, and the hold ended with it (pull request #1962, central-executor.md §2; §13 there is the order of the activation in production).
   **The
   program and its role:** the central executor is the runner program, enrolled and certified like a platform
   device, while a valid central certificate names it (`agent_runner.central.role`): the hub sends the certificate,
   the device checks it against its own verified platform log and its own keys; there is no setting of the role
   (ADR-820 §3).
   While it acts it reports no VM capacity and keeps no warm session VM; `doctor` `hardware_only` answers `central_executor`
   there by the same check.
   Since 2027-01-02 it runs no login, neither one the hub sends nor one of its own (section 2a); the sentences of this step about `claude.login`, `vnc.open` of kind `login` and the container mode describe the state before.
   Every runner of this step announces `central.requests` and `central.measurement` (from P3 an
   installation with `RELAY_URL` and `RELAY_LISTEN` also `central.relay` and `central.secrets`) as a
   capability of the release, which the hub uses only for a device a valid certificate names.
   It takes a function
   only while a valid central certificate names it (P1): the
   device requests `claude.login`, `credential.check`, `mailbox.check` and `vnc.open` of kind `login` through the
   hub's `preferred` device of P1, unchanged.
   **Measurement and renewal:** the new function `measurement` of the flag
   (`central.api` 2).
   The hub elects the device that measures and renews an owner's subscriptions among the central
   executors that announced it, for every owner one of them is eligible for (`agent_hub.usage.polling`): a runner
   device of the platform is then no candidate any more, also while every such executor is offline (a renewal by two
   parties loses the refresh token); an owner no central executor is eligible for, and every owner without a central
   executor, keeps the election of before.
   A runner device elected nothing itself before either (`quota_poll_owners`
   is the hub's word, ADR-820 §4); it now stops because the hub no longer names it.
   **Renewal rows:** for such an
   owner the hub accepts the write of a renewal only from the measuring device or another central executor that
   takes the measurement (one that took a hand-over or finishes its own renewal after the duty moved; the record's
   version check keeps a stale write out); a runner device hands every pending
   row sealed to the device key of each central executor it confirms itself and signed with its own key
   (`POST /v1/device/renewal-handovers`, 03-api.md §4.16a, 04-crypto.md §4.15c; hub migration
   `20261211140635_renewal_handover`), the executor takes it as its own pending renewal, writes it and confirms how it
   ended (`written`, `gone`, `superseded`, `refused`), and the runner device deletes its row only then; `refused`
   closes only that executor's copy and is given only once the executor's verified platform log reached the hub's
   head (a sender certified again with new keys, ADR-471, waits instead); the runner device is told `refused` once the
   newest copy of every executor is `refused`, and keeps its row while one copy is refused and another - of another
   executor or of the same executor's newer certification - is still open.
   Since 2026-12-29 (pull request #4253) this holds for the further subscriptions of both programs.
   An executor of a release before takes only Claude ones, so the hub stores a copy of a ChatGPT renewal only for an executor that announced `central.program_renewal` and answers `handed: false` while there is none.
   Since pull request #4294 a hand-over names its **generation**, a digest of the signature of the record it replaces, signed by the sender.
   A login deleted and stored again under the same ID is therefore a hand-over of its own and is never ended by the confirmation of the former one, which could have deleted the only copy of a rotated refresh token.
   A second signature beside the unchanged one carries it, so an executor of a release before opens every copy.
   A request without a generation comes from an older runner: the hub tells it how it ended only while no record of this ID was ever deleted, because later nobody can tell which login it means; keeping a row that ended costs a repeated request, deleting one that did not costs the login.
   For the same reason a runner deletes nothing on the word of a hub that does not know generations (`central.api` below 4).
   The row keeps the subscription kind of the moment it was handed over, and an executor without `central.program_renewal` is listed no row of the second kind or of an unknown one, also after its record was deleted or its ID is used by the other kind.
   Since pull request #4309 the database holds the rule against the hub code of before as well: a confirmation names the generation it ends (`confirmed_generation`), and a trigger skips one that does not (hub migration `20261229090300_renewal_proof`).
   The code of before confirms by sender, record and version alone, so during a deployment or after a rollback it could have ended the renewal of the next login.
   A skipped confirmation costs a repeated one, a wrong one costs the login; for the same reason the migration opens again, once, the confirmed rows it cannot assign to one generation.
   An executor that takes a row opened again never writes an older access token over a newer one: when the provider kept the refresh token and the record was renewed again since, the row ends as `superseded` (`renewal.outdated`).
   An executor of pull request #4294 has no such check, so hub migration `20261229104700_renewal_reopened_ended` (pull request #4321) ended every row opened again whose record was written more than once or removed since.
   Since pull request #4350 the number of writes is not the rule any more: two edits of the owner were enough to end a renewal that was never stored, and a single write may be a competing renewal.
   A renewal opened again stays recoverable, and the hub gives it only to an executor that checks freshness.
   Every runner of the release announces that check as `central.renewal_freshness`, a capability of the protocol and no switch; both renewal paths make it before every write into a record that changed meanwhile.
   Hub migration `20261229123000_renewal_reopened` marks these rows (`reopened`), also the ones `20261229104700_renewal_reopened_ended` had ended, unless the record is gone, its ID was removed since or the renewal was properly confirmed.
   Every other renewal goes to every executor as before; a marked one waits until an executor with the check asks, and while there is none the hub answers `handed: true` and `confirmed: false`.
   A marked row keeps its former confirmation, so hub code of before takes it for confirmed, gives it to nobody and leaves it for the new code, during a deployment as after a rollback.
   That hub tells the sender the former confirmation and the sender deletes its copy; the hub's copy is then the only one, and it stays recoverable.
   A trigger marks a new copy of such a renewal, whichever hub code stores it.
   Since pull request #4375 the end of a marked row does not erase where it came from: `reopened_at` (hub migration `20261229133000_renewal_reopened_at`) stays on every copy, and `reopened` alone says whether it is open.
   Before, an executor that was certified or joined after the end or a refusal got an unmarked copy when the sender asked again, also one without the check.
   A renewal that ended gets no further copy at all, marked or not: the trigger stores none, whichever hub code asks, and the sender is told the end.
   Since pull request #4419 a copy and an end at the same time do not miss each other either (hub migration `20261229170000_renewal_settled`): the trigger of a new copy and one after the confirmation take the same lock of the transaction on sender, record and replaced version, and the later one sees the earlier.
   Before, two first copies at the same time had no row to lock, the one-statement confirmation of the hub code of before did not see the copy it waited for, and a copy without a generation was not compared with the end; such a copy stayed open, and an executor could write a renewal that was settled.
   The lock is the database's, because the hub code of before runs beside the new one during a deployment.
   A copy without a generation is still stored once a record of its ID was removed, because nobody can tell which login it means.
   For the same reason the confirmation of such a copy ends that copy alone; before, it also ended the waiting copy of the next login on another executor, perhaps the only one of its refresh token.
   The hub code of before still does so until a deployment replaced it, and again after a rollback: the rule is in the hub code, not in the database.
   While a marked row waits, no device gets a claim on its record and the record moves to no other owner, for at most 7 days from `reopened_at` (ADR-092 §2): an executor without the check, elected after an owner's edit, would be refused with the replaced refresh token and mark the record, and the waiting renewal would end as `superseded`.
   Since pull request #4419 only a copy somebody can still open holds them: one sealed to the valid certification of its executor, or one whose sender may still hand the renewal over for the new certification (ADR-092 §2).
   Since that pull request the sender is told `refused` only once every executor has refused a copy sealed to its valid certification: before, the refusal of a copy for the former certification counted for the new one, and the sender deleted its row although the executor could open another copy.
   Who gets a marked row follows the asking runner: the request names its abilities (`Agent-Renewal-Features`), because after a rollback the older runner asks before its live channel announces what it takes.
   Both kinds wait alike while the owner's executors lack an ability, and a runner device with more than eight executors asks for all of them, so the one that can take the renewal gets it wherever it sorts.
   What is still not recovered:

   - a renewal whose record is gone or whose ID was removed since; where its login no longer works, the person signs in again;
   - a renewal whose mark `relogin` was written over once more before an executor with the check took it, or whose record a device marked while the hub before this rule, or one running beside the new one, still gave the claim;
   - a marked copy sealed to an older certification of its executor, when the sender deleted its own row on the word of the hub code of before: nobody can open it any more, and no new copy comes, so it holds the claims back for 24 hours after the executor's new certification and no longer;
   - a marked row whose sender kept its own row and hands it over again later than those 24 hours: the claims on its record are free meanwhile, so another device may mark the record first;
   - a marked row that waits longer than 7 days: it stays listed for an executor with the check, but the claims on its record are free again, so another device may mark the record first;
   - a renewal beside which a hub of before the rule still gave a claim after hub migration `20261229133000_renewal_reopened_at` was applied, because it ran beside the new one until the deployment ended.
     Such a claim on the stored version counts as proof of a later login, and nothing in the data tells it from one the new hub gave; a claim given before the migration was applied counts as none.
     The bound is that time, some minutes of one deployment, or as long as a hub set back to the release before runs.

   A runner of a release before this one names no abilities: as an executor it is listed no marked row until it is updated, and as a runner device with more than eight executors it asks only for the first eight, so a renewal only a later one can take waits until that device is updated.
   An executor of a release before that took such a row already, also one that was set back to such a release after it took the row, writes it without the check; because the refresh token is the same, the next renewal repairs it.
   The [runbook](../runbooks/central-executor.md) shows the marked rows that wait, so none waits unseen.
   The trigger also skips the confirmations of the hub code of pull request #4294, which chooses its rows by the generation but does not store the name.
   So after a rollback to that code a hand-over with a generation stays listed although it ended; eight such rows fill an executor's page, and later hand-overs wait until the new hub is back.
   No token is lost meanwhile: the runner device keeps its row until it is told `confirmed`, and the executor's confirmations count again once the new hub runs.
   The hub knows the kind of a renewal before it stores it: a generation that is the present record's has that record's kind, and where nobody can be listed the renewal the hub answers `handed: false`.
   **Not yet,
    and where:** the platform key's spend and the DFX key issuer stay on
    the runner devices that hold these files until P3 imports them as records (the operator's token files stayed there likewise until 2026-12-27, section 5a); a client may still address a login or a
   check to a runner device it names itself (the hub only prefers the central executor) until the strip (P6); devices
   of an organization are outside (section 6, D-538-1): they are candidates of the election only for an owner no
   central executor is eligible for, finish their own renewals and hand nothing over.
   Amended 2026-12-21 by the owner's order of 2026-12-21, "ich will jetzt die richtige lösung wo die abos auf dem hub gemanaged werden, nichts anderes": once a central executor is eligible for an owner, only central executors
   are candidates, devices of an organization included (ADR-1892 section 6).
4. **P3 central model relay**: on platform devices (devices of an organization keep their provisioning until D-538-1,
   section 6) new sessions and every renewal of a running session's provisioning get a relay grant
   (renewals happen anyway, 05-runner.md §10.2); a session keeps its old provisioning until then, so none loses model
   access.
   The guest's boot key and the pinned cryptography library of the guest agent (section 3, with the change of
   KM-37 and its import-boundary test) come with this step.
   The operator's secrets are imported as records sealed to the
   central executor (section 1, never to the platform key of ADR-470); the pool serves from records only.
   The DFX key issuer and its management key move to the central executor (section 2,
   [model-access.md](../runbooks/model-access.md)); the runner devices stop issuing keys when the desired state says
   so.
   Built, part 1 - the guest's side of this step, without the relay (`agent_guest.bootkey`, guest change
   `ADR-538-P3-boot-key`, runner migration `20261211140332_session_boot_key`; 04-crypto.md §4.15b, 03-api.md §7.1,
   05-runner.md §5.1 and §6.1): the guest's control process draws an X25519 boot key in its memory at each of its
   starts, names the public key in its session start answer (`boot_key`) and opens items sealed to it (HPKE of
   04-crypto.md §1); the golden unpacks the pinned `cryptography` wheel for the control process alone
   (`/opt/agent-guest/crypto`, root, no access for group or others - the control process runs as root and the guest
   agent has no other account besides `platform` of its API process, which gets no access), and KM-37 and both
   stdlib-only tests of the guest name the exception.
   The runner keeps the reported key with the session
   (`runner.session.boot_key`) and sees from the answer alone whether a guest has one; a guest without one keeps the
   former path (section 4).
   What part 1 left open - the relay, its grant and the `info` of the sealed items, the raised
   minimum guest stand, and how a running session's key is renewed after its control process restarts within a boot
   ([guest-services-restart.md](../runbooks/guest-services-restart.md)) - is part 2.
   Devices of an organization get
   the same guest and report a key as well; nothing is decided for them (D-538-1).
   Built, part 2 (pull request #1030) - the relay of section 3a: the grants (`agent_runner.relay.grants`, 04-crypto.md
   §4.15d), the relay with its families and wires (`agent_runner.relay`, settings `RELAY_URL` and `RELAY_LISTEN` of the
   central executor), the hub's list, grant store and reports (`agent_hub.central.relay`, hub migration
   `20261212130513_relay_grants`), the runner's relay form (`agent_runner.model.relay`, runner migration
   `20261212130515_relay_grant`), the guest's opening of the grant (`agent_guest.relay_grant`, guest change
   `ADR-538-P3-relay`) and the raised minimum guest stand.
   The operator's secrets of this step are **central secrets**
   (04-crypto.md §4.15e): `agent-hub platform secret --kind platform-key|management-key|pool` seals each to the device
   key of every valid central executor (section 1) and signs it with the root; the hub stores ciphertext
   (`agent_hub.central.secrets`, `hub.central_secret`) and hands each executor its own entries
   (`GET /v1/device/central-secrets`, function `secrets`, feature `central.secrets`).
   The central executor opens them
   in memory (`agent_runner.relay.secrets`): the relay serves DFX access with the platform key from its secret; the
   DFX key issuer and the measurement of the platform key's spend run there with the secrets (`agent_runner.relay.keys`);
   every token of the pool is written into a further subscription of the operator with `use: pool` (section 2), which
   the hub orders as `shared` and the relay serves from that record.
    The relay reads no token file and no key file; since 2026-12-27 no device reads a token file either (section 5a).
   A
   runner device of the platform stops issuing DFX keys and measuring the spend while the hub names `secrets`.
   Left to
   later steps, as this decision assigns them: the operator's GitHub token, which becomes a GitHub identity record of
   the operator (section 2) used only by the GitHub operations that move with P4 (section 4, step 5), the
   re-sealing of these secrets for the central platform key (P5, section 5 "Use"), and the deletion of the token and
   key files on the runner devices with the refusal of their settings (P6, sections 5 and 6) - until then a runner
   device keeps the platform key file for the direct provisioning of its sessions whose guest has no boot key
   (section 4).
   A running session's boot key is renewed through the relay's own answer: a guest whose control
   process started again answers a relay provisioning `stale` with its new key, which the runner keeps in
   `runner.session.boot_key` and reports (`relay_key`), so the central executor seals the next grant to it.
5. **P4 operations**: `github.*`, `mail.find`, `dfx.debug`, `github.connect`, the MDM calls of the Mac controllers,
   the CI controller itself with its GitHub calls (E-78) and the key conversion and installation reads of `agent-ci setup`, the
   registry calls (reads and pushes) of the CI controller's image builds with their token (section 6), the
   revocation of minted tokens (the runner devices hand their `github_minted` hashes to the central executor), the pull
   requests' outcome reads, the branch keeper's reads and merge commit
   and the moved-target check, the personal harness rules and the GitHub
   login line of every session start, `rules.set`, and the hosted orchestrator's state across a VM switch (section 2: no new row
   under `CK`, also for a guest without a boot key, and the re-sealing of the rows left in `runner.orchestrator_state`
   at each start of the runner) run centrally; from this step the workspace transfers of
   `github.checkout`, `github.bundle`, `github.merge_base`, `github.commit` (also with `merge: true`) and the branch
   keeper's merge are sealed
   between the central executor and the guest's boot key for every guest that has one (section 4); a guest without a
   boot key keeps the old path until its VM moves to a golden of P3 or later.
   By the orchestrator's decisions of 2026-12-15 under the owner's mandate of that day, reversible by the owner, P4 also contains: the GitHub reads with a credential of Q2 (section 2), the CI controller's loop with its GitHub and registry calls (Q3, an amendment of its own within P4), `rules.set` of the level `personal` (Q4) and the Telegram bridge with `telegram.link` (Q5, variant A).
   For Q5 there was no recommendation; the orchestrator chose variant A under the same mandate, as [KONZEPT part D](../KONZEPT.md#d-offen) records.
   Moving live credentials - the App key and registry token of the CI controller, the bot token of the Telegram bridge - is left out of P4.
   By the proposal of pull request #1448 of 2026-12-16, confirmed by the orchestrator on 2026-12-19 under the owner's standing rule (section 2), P4 also contains the container mode of `LOGIN_SANDBOX` for the logins of the central executor on the hub host; pull request #1860 builds it as an opt-in setting.
   The container mode comes before the first certification of the hub host in production: it is confirmed by the orchestrator on 2026-12-19, and until a person approved its activation the hub host was to be neither enrolled nor certified.
   Until then every central function, the operations of P4 that the central executor carries out (not those rule E-88 gives the hub) among them, stayed on the runner devices (P2 above).
   The owner's approval of 2026-12-21 ended this hold (pull request #1962, central-executor.md section 2).
   Part 6 of P4 (pull request #1846, section 4b point 8) builds the execution part of the central executor and registers the reconcile step `central_operations`; it acts only while a valid central certificate names the installation, so in production, where by this hold no executor was certified, it made no call and wrote nothing while the hold stood.
   By rule E-88 ([ADR-1316](1316-hub-work-runs-only-on-the-hub.md)) the outcome reads, the branch keeper's reads and the moved-target check named above go to the hub instead (section 4b points 6 and 7), and so does every item of this list ADR-1316 places on the hub.
6. **P5 central platform key** (section 5): the release that knows the central family is on the central executors and
   in the operator CLI; the operator certifies its first epoch and wraps it for the central executors only; `CK` are
   sealed for it, the operator secrets re-sealed, and every new secret goes to it.
   No device is decertified.
7. **P6 strip**: every VM of every runner device of the platform runs a guest of P3 or later (raised minimum guest
   stand, section 4); then the recipient rule and the hub deletions of section 5 are in force; then the runner code of
   section 6 is removed, the settings are refused, `hardware_only` fails on anything left, the clients rotate every
   person's `CK` once, the operator's secrets are re-issued at their providers (section 5), and every existing runner
   device of the platform is stripped with the runbook (devices of an organization: section 6, D-538-1)
   ([runner-installation.md](../runbooks/runner-installation.md) "Strip an existing runner device").
   The runner devices added before P6 under the owner's exception of 2026-12-16 (section 6) are stripped the same way.
8. **P7 sealed content** (section 4a): session keys sealed to the guest's boot key by the central executor, boundary B4
   changed accordingly, prompts, records and checkpoints sealed between guest and reader; the recipient rule for the
   scopes `org` and `wg`, the scheduler's `keys_pending` by the session-key path and the one-time rotation of every
   organization and workgroup key; the runner drops its scope keys of organizations and workgroups.
   Running sessions
   move at their next start or restore.
   P7 also contains, as its last steps (section 4a, placed with D-538-3): the
   platform read tools answered by the central executor under the session key; a boot key for the guests of the work,
   test and browser VMs; with it the sealed workspace mirror, the sealed logs of test runs and work VM jobs, the
   sealed parameters and results of `workvm.*`, `test.run`, `browser.*` and `subagent.*`, and the `browser.action`
   record, the `browser.state` event and the frames of the live picture handed sealed by the browser VM's guest; the
   screen of `vnc.open` kind `session` with a tunnel key sealed to that guest's boot key; the `review` answer for the
   CI controller by the central executor; the checks of that content in the session's guest instead of the runner
   (the size declaration of ADR-390 and the holds of ADR-552 and ADR-655, their outcome handed to the runner as
   metadata); and the text of the task operations and of `review.verdict` and `security.report` on the path of the
   session's events, with the quote check of
   `task.mode` at the party that verifies the prompt.
   The attachments of a prompt and the files of the window are opened and sealed to the guest by the party that
   seals the prompt, and the duplicate join of `test.run` and the formal checks of sealed parameters move with the
   other checks.
   P7 starts with the complete inventory of section 4a and is done only with these steps and an empty
   inventory.
   Order: the recipient rule for `org` and `wg`, the rotation and the dropping of the runner's scope keys
   come last, after every function that needs the workgroup key has moved (section 4a).
   The content of `mac.*` on a dedicated Mac is not part of P7 (section 4a).

### 8. Threat model

- *Compromised guest* (from P7): it reads what its own sessions read anyway, with their session keys (section 4a) -
  no workgroup or organization key, no other session's content, no credential and no session grant of another VM;
  the keys live in memory for the boot.
  Before P7 the guest holds no key (B4) - from step P3 none but its boot key
  (section 3), which is no scope key and opens only what is sealed to this guest.
  Exception (KM-41, as KM-37 states it):
  the guest of a hosted orchestrator holds the agent's own key pair in memory, which opens what the agent's user can
  read - that user's `CK`, every scope of the user and every credential record of the user (KM-40).
  This is the same
  residual as for a compromised runner host below, with the same remedy (a new pairing of the orchestrator, the old
  agent revoked) and the same open decision (D-538-5).
- *A person who drives a login's browser* (screen of ADR-106) or a page that attacks it: it acts inside that login's
  VM on the central executor's host, which holds no key of the central executor and only that login's magic link and
  session; what it reaches is that one login, as today on a runner device.
  Residual: an escape from the VM would reach
  the host that holds the keys - the reason the login's browser runs in a VM and never as a process there.
  Since 2026-12-16 that host is the hub host (D-538-2), so such an escape reaches the hub host as well.
- *Claude Code on the central executor's host* (section 2): both login ways start the program in a terminal under the
  service's own account, with a clean environment but without a sandbox, as the runner does today - the setup-token
  relay (`claude setup-token`, `login/relay.py`) and the full login of a further subscription
  (`SUBSCRIPTION_LOGIN_ARGV`, default `claude auth login --claudeai`, `login/full_login.py`, ADR-092), of which only
  the browser runs in a login VM.
  A faulty or compromised release of that program would run under the account that
  holds the central platform key - the same reach as a compromised central executor below.
  Mitigation today: the
  version is pinned and passes the upgrade gate
  ([claude-code-upgrade-gate.md](../runbooks/claude-code-upgrade-gate.md)) before it is installed.
  Whether the
  program of both ways moves into a login VM as the browser does - then no foreign program runs on that host - is
  open decision D-538-4 (section 9; recommendation: yes); until then this is an accepted residual.
  The host decision
  D-538-2 (2026-12-12) did not take it.
  Its change of 2026-12-16 did not take it either; with the central executor on the hub host, a faulty or compromised release of that program runs on the hub host as well.
- *Compromised device of an organization*: unchanged until D-538-1 (section 6): it holds what its organization's
  credentials and keys give it today, never the platform key (ADR-470).
- *Compromised runner device* (of the platform): before, it could open every credential of the platform (ADR-470); after the strip it
  holds no credential at rest, no platform key, no `CK` and no `cred` key - the organization and workgroup keys only
  until P7 (section 4a) -, and nothing credential-related is addressed to its device key any more (section 5).
  It still
  registers the operations of the sessions it runs, so it can have the central executor run `github.*`, `mail.find`
  and `dfx.debug` with the acting users' credentials and read the results: a residual bounded by the rights of those
  users and the releases of the workgroups of its own sessions, as for a compromised guest today, and ended by the
  decertification of the device.
  Until the work and test VMs get a boot key (D-538-3), it also reads the workspace it
  mirrors between a session VM and its work and test VMs.
  **What a stripped runner still reads in its process after
  the first release of P7**, until the last steps of P7 (sections 4a and 7) are done: the parameters and results of
  the operations it executes on its VMs (`workvm.*`, `test.run`, `browser.*` - with the text typed into the browser
  VM, also passwords, its downloads and screenshots, the content of the `browser.action` and `browser.state` records,
  the frames of the live picture and the screen of `vnc.open` kind `session` with what a person types there -,
  `subagent.*`), the text of the task operations and of `review.verdict` and `security.report`, the logs of test runs and work VM jobs, and that workspace mirror; the answers of
  the platform read tools only until the central executor serves them.
  Also after P7, until the step of section 4a
  for the dedicated Macs: the commands, output and workspace of `mac.*` on a Mac it controls and that Mac's screen
  (`vnc.open` kind `mac`).
  Until the last step
  of P7 it also still holds the scope keys of its organizations and workgroups, for the functions that have not
  moved yet (section 4a); after P7 it holds no scope key and reads no session content in its process, except the
  content of a dedicated Mac it controls (the commands, output and workspace of `mac.*` and the Mac's screen of
  `vnc.open` kind `mac`, section 4a); what it can still take as a host is the residual
  below.
  Residual of the transition: a device that copied a person's `CK` or an organization's `cred` key before the strip
  can open the records sealed under it until that person's or organization's rotation is done (section 5), and an
  organization or workgroup epoch it copied before P7 keeps opening the content sealed under it before that rotation
  (section 4a).
  The secrets a runner device used or read before the strip - persons' GitHub tokens and subscription tokens,
  commit signing keys of persons and companies, organizations' GitHub App keys, mailbox passwords, persons' Anthropic
  API keys, KAS logins, the `dfx.debug` sign-in, the key pairs of hosted orchestrators whose state it read - stay valid
  until they expire or are re-issued; the operator's secrets are re-issued at the strip, the
  others are a residual their owners end with the remedy section 5 names.
  Residual: a host controls its VMs (memory, disk) and can attack the sessions running on it while
  they run, also by giving the central executor a key of its own instead of the guest's boot key; Apple
  virtualization offers no attestation that would close this.
  What it can take is the session grants and session keys
  of its own running sessions and the content of those sessions (A7) - and, from the VM of a hosted orchestrator
  running on it, the agent's own key pair in that guest's memory (KOR-57, KM-41), which opens what the agent's user
  can read: that user's `CK`, every scope of the user and every credential record of the user (KM-40).
  It never takes
  a provider credential, the central platform key or the keys of users whose orchestrator does not run on it.
  The
  residual is accepted until the owner decides where orchestrator sessions run (open decision D-538-5, for example
  only on hosts the operator hardens); its remedy is a new pairing of the orchestrator and the revocation of the old agent
  ([ADR-320](320-hosted-orchestrator.md)).
  The boot key a central executor seals the result of a handed-over operation to is signed by the session's runner (section 4b point 3, 04-crypto.md §4.15f): the hub cannot substitute it, and a substitution needs that runner - this residual of a compromised runner host, not a new one.
  The other way round, the executor signs every value it gives the session's device (`central-answer-sig`), so the hub cannot put a result, an archive part or a pre-check answer of its own in place of the executor's; a compromised runner host, which carries these values to its guest, can still withhold or alter what reaches its own sessions - the same residual.
- *Hub application and the boot keys of the relay grant* (step P3, not changed by step P4): the hub lists a session's boot key to the central executor from the runner's unsigned report `relay_key` (section 3a, 04-crypto.md §4.15d), so a hub that names a key of its own receives the session grant sealed to it.
  What it gains is the grant token of that session, model access metered to the session until the grant ends - no content of the session and no provider credential; a known residual.
- *Compromised CI controller* (its account or the host of its pool device), until P4: besides the App key it holds the
  registry token of the withdrawn exception of section 6 (E-78) and can publish any image under the image repositories of the
  build rules, also under their channel tags.
  The hosts of DEV and STG follow those tags by themselves, so this reach
  is code execution on DEV and STG.
  Bounds: the token's scope at the registry (only those image repositories, read and
  write), and no build rule on `main` or `master`.
  Corrected 2026-12-16 (pull request #1396): that bound does not keep production's tag out of reach - the token can write every tag of those repositories, also one production follows (section 4c point 5).
  It ends with P4 (the central executor
  holds the token) and the re-issue of P6; its remedy is to revoke the token at the registry and issue a new one.
  Corrected 2026-12-16 (pull request #1396): the central executor gets a token of its own (section 4c point 1), so a token on a pool device is not ended by P4 and not re-issued at P6; its reach lasts until the rollout of section 4c revokes it (point 9), at the latest until P6.
- *Image builds on the central executor* (section 4c, pull request #1396), residual risks:
  - The registry token can write every tag of its image repository, also a tag production follows (for example `latest`); the executor writes only commit SHAs and the channel tags of signed rules, but whoever controls the central executor, or its host, can write any tag; remedy: revoke the token at the registry and issue a new one.
  - If the central executor runs on the hub host (the decision pull request #1387 records), whoever controls the hub host reaches that token, the App key of the `github_app` record and the root-signed build rules in clear as well; the rules give such a party no reach of their own, since it cannot sign a new one.
  - A runner device the hub places a build on controls its VM and can hand up an image of its own choice; the executor checks the form of the archive, not that it was built from the head, and publishes it under the channel tag, which is code execution on DEV or STG - as on the pool device today.
  - Bounds of that: only the channel tags of the signed rules, never a production branch, and builds go to any device the hub chooses, so the reach is not tied to one device; remedy: decertify the device, and the next head of the branch replaces the image.
  - A build of each head on two devices with a comparison of the digests would close it; it needs reproducible builds and is not part of this step.
  - A compromised hub, which runs the loop, can withhold or delay builds and place a build on a device of its choice, but it can neither name another repository, image or tag nor add a rule: the executor takes only rules the root signed.
  - Nor can it have a commit judged or built that is not the current head of the rule's branch, or a channel tag moved to a commit the branch no longer contains (the executor reads the head itself before `judge` and `fetch` and checks containment before every write of a channel tag, section 4c point 2).
  - It cannot move a channel tag back to an older head either: the executor writes a channel tag only forward along the branch (section 4c point 2).
  - It can replay no rule version the executor has seen replaced or removed, but it can withhold a newer version or a removal from an executor that never saw it; remedy: revoke the registry token.
  - A head force-pushed away between the executor's last check and the write of the channel tag is still published, a window of the registry call only; the next head replaces it.
  - The executor's spool holds at most one head archive and one image archive per rule and removes them with the head's outcome (section 4c point 4); these files are code and images, no credential.
  - The key of the `github_app` record belongs to the builds' own App, whose only permissions are Contents read and Metadata read on the repositories of the build rules: whoever controls the executor or its host can read the code of those repositories with it, and nothing else - no branch, workflow, status or check run, so no forged `agent/approval`.
  - The App "agent CI" of the CI controller (ADR-871 §10, write on contents, workflows, actions, checks and pull requests) is not used by the builds, and its key never reaches the central executor through section 4c.
  - Amended on 2026-12-19 ([hub-only-merge-github-enforcement.md](../runbooks/hub-only-merge-github-enforcement.md)): the two points above hold for the builds' own App until the single-App work retires it.
    After that the central executor holds a key of its own of "DFX Agent", the App "agent CI", and whoever controls the executor or its host can request tokens with every permission of that App, a forged `agent/approval` included.
    The narrowing to Contents read and Metadata read is then the executor's own choice per token, and the remedy for a suspected host is revoking only its key on the App's page.
  - Whoever can push to a branch of a rule decides the image of DEV or STG, as today.
- *Compromised central executor*: every credential of the platform and the session content of every organization with
  platform access (it holds their keys, section 4a) – what a compromised platform device can open today under ADR-470
  and ADR-471, now on one host the operator hardens instead of on every device.
  Organization devices stay outside
  (section 4a).
  Mitigation: decertification of the central executor (its certificate, a new epoch of the central
  platform key, rotation of the organization and workgroup keys by their holders and of every person's `CK` and every
  organization's `cred` scope by the clients as in P6, and re-issue of the operator's secrets at their providers)
  and the hardening of its host.
  By D-538-2 as changed on 2026-12-16 that host is the hub host and never a runner device: the central executor shares no host with session VMs, but it shares its host with the hub application ("Compromised hub host" below).
- *Hub application*: unchanged; it never holds the platform key, `CK` or a credential.
  Since 2026-12-16 it shares its host with the central executor, but no key, account or process (section 1).
- *Compromised hub host*: since 2026-12-16 the central executor runs on the hub host (D-538-2 as changed, section 9).
  Whoever controls the hub host therefore reaches the central executor's keys - the central platform key, every `CK` and the keys of every organization with platform access - and with them every credential these keys open: the same reach as a compromised central executor above.
  This changes the threat model of D-538-2 of 2026-12-12, which had ruled the hub host out because a compromised hub host yielded ciphertext only ([KONZEPT §5](../KONZEPT.md#k-5), ADR-003).
  What still separates the hub application from the central executor: separate processes under separate accounts, no shared key, and the central executor's keys and the credentials it opens never enter the hub's process, so the hub application stays blind as a process (section 1).
  What no longer separates them: the host boundary; root on the hub host, or a process that escapes to it from the hub, from the central executor or from the sandbox of a login (the container per login of section 2; it shares the hub host's kernel), reaches both.
  That container mode is confirmed by the orchestrator on 2026-12-19 under the owner's standing rule and built as an opt-in setting by pull request #1860, to stay unused until a person approved its activation; the owner approved it on 2026-12-21 (pull request #1962, central-executor.md section 2).
  The zero knowledge towards the hub of [KONZEPT §5](../KONZEPT.md#k-5) holds for the hub application, not against whoever controls the hub host; the decision of 2026-12-16 places the executor there despite that reach.
  This reach is recorded as an open deviation of its own: the row "[E-62](../KONZEPT.md#e-62) Kompromittierter Hub-Host" of the [open deviations](../KONZEPT.md#d-offen).

### 9. Open decisions

- **D-538-1** Organization devices (a customer's own hardware): how rule E-62 applies to them.
  Model traffic: (a) the
  central relay as for platform devices, or (b) the provider credential sealed end to end to the guest gateway of the
  organization device (the runner carries it and cannot open it), so the content of the customer's sessions does not
  pass DFX's central executor.
  Credential wraps and credential operations (section 6, recorded exception until this
  decision): (a) the central executor receives the customer's credentials with the consent of ADR-060 and runs these
  functions for the customer's sessions, so the organization device is stripped like a platform device; or (b) a
  central executor that the customer operates on its own hardware, never a runner device, with the same recipient
  rule.
  Recommendation: (b) for both, because the purpose of an organization device is that the content and the
  credentials stay with the customer; it keeps E-62 (no runner device holds a credential) without handing the
  customer's keys to DFX.
  Residual of (b) for model traffic: the provider credential is in plaintext inside the VM's
  gateway, and the organization's runner host controls that VM's memory (section 8), so whoever controls that host
  can take the credential - unlike section 3 for platform devices, where no provider credential reaches a VM.
  The
  customer accepts this for its own hardware with (b).
- **D-538-2** Where the central executor runs - **decided by the owner on 2026-12-12, changed by the owner on 2026-12-16**: the central executor runs on the hub host, never on a runner device.
  The owner's words of 2026-12-16: "nein, zentrale stelle ist [the hub host], niemals ein runner" and "auf [the hub host] löuft der agent api, das ist der hub, das ist die zentrale".
  The decision of 2026-12-12 ("go" to the recommendation (c)) had placed it on a host of its own, neither the hub host nor any runner device, and had ruled out the options on the hub host because a compromised hub host would reach every credential and every organization key, against [§5](../KONZEPT.md#k-5).
  The decision of 2026-12-16 places the executor there despite that reach (section 8, "Compromised hub host").
  The options were: (a) a process under its own account on
  the hub host; (b) a service VM on the hub host, which would need nested virtualization; (c) a host of its own that
  the platform operates, chosen with virtualization.
  The
  requirement of 2026-12-12 that the host must run the login VMs - hardware virtualization for Lima, the work image
  with its updates, and room for the parallel logins of ADR-100 - no longer applies to the hub host: there no login
  runs nested in the hub host's VM; the owner's words of 2026-12-16 doubt that a login needs a VM of its own and, if one is needed, place it in a separate Lima VM next to the hub host's VM; a container per login is the proposal of pull request #1448 (section 2).
  It is confirmed by the orchestrator on 2026-12-19 under the owner's standing rule and built as an opt-in setting by pull request #1860, to stay unused until a person approved its activation; the owner approved it on 2026-12-21 (pull request #1962, central-executor.md section 2).
  The two further questions the text of D-538-2 named are not
  part of this decision and stay open as D-538-4 and D-538-5.
- **D-538-3** Sealed session content (P7, section 4a): (a) the central executor is the session's executing principal
  towards the readers - it checks each prompt's author signature (B2) before it seals the prompt to the session key,
  seals and signs the session's events under the workgroup key (E3/E5 of 04-crypto.md §6.4 extended to central
  executors) and derives `dk_e` from the workgroup key it holds; all session content then passes the central executor;
  or (b) the session key is wrapped for the readers of the workgroup (a wrap event under the workgroup key), the guest
  signs the session's events with a per-boot signing key certified by the central executor, and the dedupe tags are
  made by the central executor.
  Either way the central executor, which holds the workgroup key, does the
  pull-request links, involvement rows, the CI area's link reads and its `ci.check` events of section 4a (with (b)
  like the dedupe tags).
  The same decision places two paths of the work and test VMs: the logs of test runs and work
  VM jobs, which the runner sealed under `k_log` from the workgroup key until the ADR-080 addendum of 2026-12-12 (no log is stored since) - the central
  executor would seal them, the runner carries what the VM gives it to the central executor sealed to its key - and the
  workspace mirror between a session VM and its work and test VMs, which have no boot key: until they get one (a step
  of P7), the runner carries that workspace in plaintext, a residual of section 8.
  It also places the two groups of
  section 4a that read session content in the runner process: the platform read tools, which the central executor
  answers from P7 under the session key (with (a) and with (b)), and the content of the operations the runner
  executes: the parameters and results of `workvm.*`, `test.run`, `browser.*` and `subagent.*`, sealed between the
  session's guest and the executing VM's guest once those VMs have a boot key; the `browser.action` record, built by
  the browser VM's guest and written as an event by the party that writes the session's events (with (a) the central
  executor, with (b) the guest with its per-boot signing key), like the `browser.state` event; the frames of the
  live picture, sealed under `k_frame` by the central executor with (a) and with (b); the attachments of a prompt and
  the files of the window, opened and sealed to the session's guest by the party that seals the prompt to the
  session key; the screen of `vnc.open` kind `session`, whose tunnel key is sealed to the browser
  VM guest's boot key; the `review` answer for the CI controller, given by the central executor; and the text of the
  task operations and of `review.verdict` and `security.report`, on the same
  path as the session's events, with the quote check of `task.mode` (ADR-098 §3) and of `rules.set` (ADR-478) at the party that checks the
  prompt's author signature (with (a) the central executor; with (b) this decision names that party as well).
  The checks the runner makes on the sealed
  content today (ADR-390, ADR-552, ADR-655) move into the session's guest (section 4a).
  Until then the runner reads them, the same residual of section 8.
  The content of
  `mac.*` on a dedicated Mac is not placed by this decision: it is the named residual of section 4a with a step of
  its own.
  Recommendation: (a), because it
  needs no new key in the guest beyond the session key and keeps every reader's verification rules as they are apart
  from one new author kind.
- **D-538-4** Whether Claude Code of both login ways - `claude setup-token` of the relay and `claude auth login` of
  the full login - runs as a process of the central executor's host, as section 2 says, or in a login VM like the
  login's browser (section 8).
  Recommendation: in a login VM, so that no foreign program runs on the host that holds
  the keys.
- **D-538-5** Where hosted orchestrator sessions run, whose guest holds the agent's key pair (section 8): on any
  runner device as today, or only on hosts the operator hardens.
- **D-538-6** (question Q1 of step P4, section 4b point 3) How a large archive travels between the session's runner and the central executor - **decided on 2026-12-15 (22:15 CET) by the orchestrator under the owner's mandate of 2026-12-15 (finish every open pull request, decide alone), reversible by the owner: option (a)**.
  Archives (checkout, bundle, merge_base, the keeper's merge, the commit snapshot and the workspace listing) travel directly between the session's runner and the central executor over the executor's TLS front, like the relay; the runner carries only ciphertext and the hub sees only metadata; small results stay on the transfer relay.
  The item is sealed either way (04-crypto.md §4.15f and §4.15g), so neither option lets the carrier read it.
  The options were:
  - (a) Directly: the runner reaches the executor through the executor's TLS front, as the gateway reaches the relay (section 3a), and the executor takes only parts of an operation the hub routed to it from that session's device.
  - (b) Through the hub: the parts pass the memory of the hub's process in bounded pieces, as the small results do, and a restart of the hub loses the transfer.
  - Facts for the choice: an archive is up to 512 MiB (05-runner.md §12.1); with (b) every byte passes the hub's one process, and receiving the body counts towards the 100 ms bound of every hub call (ADR-1191 section 2).

### 10. Superseded parts

- [ADR-007](007-devices-receive-org-key.md), [ADR-075](075-resource-choice.md),
  [ADR-471](471-platform-devices-serve-every-organization.md): runner devices of the platform no longer receive
  organization and workgroup keys once session content is sealed to the guest (section 4a, P7); the central executor
  joins and receives them like a platform device; devices of an organization keep their own (section 4a, D-538-1).
- [ADR-010](010-model-access-and-gateway.md): the gateway in the VM no longer injects a provider credential; it forwards
  to the central model relay, which does (section 3).
- [ADR-011](011-claude-subscription-login.md): "both run on the execution device host" – they run in the central
  executor.
- [ADR-074](074-own-device-without-terminal.md): the signed manifest of the own-device package no longer carries
  Claude Code for the host, with the decision of D-538-1 (sections 6 and 9).
- [ADR-099](099-mailboxes-read-by-the-platform.md), [ADR-110](110-dfx-debug-queries-by-the-platform.md) §1:
  `mail.find` and `dfx.debug` are executed by the central executor, not by the runner on the device (section 4).
- [ADR-015](015-github-app-device-flow-rest-only.md): the device flow and every GitHub REST call run in the central
  executor, not on the runner device.
- [ADR-051](051-login-reads-the-terminal-screen.md): `claude setup-token` runs in the central executor; the reading of
  the screen stays as decided.
- [ADR-065](065-github-existing-token.md): the existing token is checked and stored by the central executor.
- [ADR-077](077-github-every-repository.md): `github.connect` with its device flow runs in the central executor.
- [ADR-084](084-fix-conflicts-by-merge-commit.md): `github.pull_status` and the merge commit's GitHub calls run in the
  central executor, not on the device assigned to the workgroup (section 4).
- [ADR-352](352-base-into-task-branches-in-seconds.md), [ADR-386](386-migration-numbers-of-parallel-pull-requests.md)
  §3, [ADR-497](497-a-moved-target-branch-is-never-a-reason-to-wait.md),
  [ADR-504](504-migration-ids-instead-of-numbers.md) §6: the branch keeper's GitHub reads, its merge commit with the
  signature and the moved-target check run in the central executor; the workspace export and import are sealed
  between the guest and the central executor; the runner keeps the timing of the round (sections 2 and 4).
- [ADR-070](070-personal-connections-follow-the-instruction.md): `OPERATOR_GITHUB_USERS` and the operator's token
  are no runner settings; the operator's GitHub identity is a record the central executor uses (sections 2 and 6).
- [ADR-079](079-no-approval-as-precondition.md) decision (c): the operator pool is served by the central executor
  from further subscriptions of the operator; `OPERATOR_SUBSCRIPTION_DIR` serves nothing on any device, and the organizations come from the platform log alone (section 5a).
- [ADR-106](106-vnc-when-a-human-is-needed.md): the login VM with its screen runs on the central executor's host,
  isolated from its keys, and `vnc.open {kind: "login"}` is routed to the central executor (section 2).
- [ADR-100](100-parallel-subscription-logins.md) §3: the login VMs run on the central executor's host, never on a
  runner device (section 2).
  On the hub host no login runs in a nested VM; a container of its own per login is the proposal of pull request #1448, confirmed by the orchestrator on 2026-12-19 under the owner's standing rule, and a separate Lima VM next to the hub host the owner's option if a VM is needed (target, section 2).
- [ADR-387](387-tasks-the-system-books-as-completed.md): the central executor reads and reports the pull requests'
  outcome for sessions on platform devices (section 4).
- [ADR-325](325-dedicated-mac.md) §6a: the operator's MDM connector runs in the central executor; the Mac controller
  asks it for the erase of its box (section 2).
- [spec 16 §18](../spec/16-ci-runners.md) (decision D-4 of 2026-11-30): the GitHub App "agent CI" and its calls move
  from the CI controller on the pool device to the central executor (section 2).
- [ADR-865](865-container-images-of-branch-heads.md), [spec 16 §18.8](../spec/16-ci-runners.md): the hub runs the loop of the build rules, which the root signs, and orders the build VM; the registry token and the registry calls are a central record and calls of the central executor (section 4c).
  The CI controller on the pool device builds no image, and the commit status `agent/image` of ADR-865 §4 is not written until ADR-1316 P11a.
- [ADR-871](871-agent-dfx-swiss-the-only-approval-authority.md) "Which App" (the owner's decision of 2026-12-09 to create no further App), for image builds only and subject to the owner's merge of pull request #1396: the builds read GitHub with an App of their own, with Contents read and Metadata read only (section 4c point 1).
- [ADR-1316](1316-hub-work-runs-only-on-the-hub.md) D-6, for image builds only: the build VM receives no registry token and no read token (section 4c point 6).
- [ADR-072](072-session-context-resume.md) §8, [ADR-650](650-from-a-pull-request-to-every-involved-task-and-session.md)
  §2, [ADR-691](691-ci-check-page.md): the pull-request links, the involvement rows and the CI area's link reads and
  `ci.check` events need the workgroup key, which runner devices of the platform lose with P7; who does them then is
  part of open decision D-538-3 (section 4a; recommendation: the central executor).
- [ADR-370](370-github-quota.md): the GitHub quota is counted and measured by the central executor that runs the
  operations and the branch keeper's reads.
- [ADR-681](681-github-app-company-identity.md): the central executor holds the App's private key and mints the
  installation tokens for sessions on platform devices; the organization's `cred` scope is rotated at the strip
  (section 5, P6).
- [ADR-052](052-operator-subscriptions.md): superseded; the token files and their settings are replaced by further subscriptions of the operator with `use: pool`, and they ended on 2026-12-27 (section 5a).
- [ADR-053](053-operator-github-account.md), [ADR-078](078-github-identities.md) §7: the token file is replaced by a
  GitHub identity record of the operator.
  ADR-078 also in its holder of identity records and signing keys: for
  sessions on platform devices that is the central executor (sections 2 and 4).
- [ADR-081](081-model-access-fallback-and-dfx-access-on-own-hardware.md) §7: the DFX key issuer and the management key
  are central.
- [ADR-090](090-every-subscription-logged-in-centrally.md) §2 and §4,
  [ADR-092](092-full-subscription-login-and-renewal-on-the-device.md),
  [ADR-100](100-parallel-subscription-logins.md): login, renewal and measurement by "the platform device" mean the
  central executor.
- [ADR-320](320-hosted-orchestrator.md) §4: the orchestrator's state is sealed between the guest and the central
  executor and carried by the runner as ciphertext; the runner no longer seals it under `CK` (section 2, P4).
- [ADR-344](344-personal-harness-rules.md), [ADR-478](478-harness-rules-on-four-levels.md) (level 4 and the device
  author of `rules.set`): the central executor opens the personal rules and hands them sealed to the guest, and writes
  them for `rules.set`; a runner device of the platform no longer opens them (section 2, P4).
- [ADR-418](418-subscription-mailboxes-from-kas.md): runner devices of the platform no longer cache the `kas` record
  (the credential cache goes with P6, section 6), and the check of the mailbox it sets runs in the central executor
  (`mailbox.check`, section 2).
- [ADR-098](098-working-modes.md) (the mode `subscription_login`): login and renewal of subscriptions run in the
  central executor, not on the platform device that runs the session (section 2).
  ADR-098 §4 and §7: a driver in the
  runner uses no credential and reads no external state with one - it requests operations, which the central executor
  runs with the credential (section 4) -, and an access of a mode is a record sealed to the central executor, never a
  sealed credential on the platform devices that serve the mode.
  ADR-098 §3: the quote of `task.mode` is checked by
  the party D-538-3 names for verifying a prompt, not on the device, with the last steps of P7 (section 4a); so is
  the quote of `rules.set` of [ADR-478](478-harness-rules-on-four-levels.md).
- [ADR-085](085-browser-as-platform-operation.md) §4 and §6: with the last steps of P7 the browser VM's guest builds
  the `browser.action` record and masks the text of a password field, and the party D-538-3 names for the session's
  events writes the event; its author is no longer the runner device.
  The `browser.state` event and the frames of
  the live picture follow: the guest hands them sealed, that party writes the event, and the central executor seals
  the frames under `k_frame` (section 4a).
- [ADR-106](106-vnc-when-a-human-is-needed.md), further: with the last steps of P7 the tunnel key of `vnc.open` kind
  `session` is sealed to the browser VM guest's boot key and the runner splices ciphertext; the screen of kind `mac`
  stays with the residual of the dedicated Macs (section 4a).
- [ADR-059](059-work-vm-on-request.md): with the last steps of P7 the parameters, results and workspace archives of
  `workvm.*` are sealed between the session's guest and the work VM's guest; the runner carries ciphertext and no
  longer reads the VM's output or re-packs its archives - the guests bound and check them (section 4a).
- [ADR-076](076-situation-view-and-attention-categories.md) §3, [ADR-387](387-tasks-the-system-books-as-completed.md)
  (`task.complete`): the text of `human.question`, `human.approval` and `task.complete` is sealed by the guest under
  the session key and written by the party D-538-3 names; the runner no longer checks or reads it (section 4a).
- [ADR-109](109-prompt-attachments.md) §5, [ADR-544](544-window-ssh-tmux-attach.md) ("Files into the window"): with
  P7 the attachments of a prompt and the files of the window are fetched, opened and sealed to the session's guest by
  the party that seals the prompt to the session key; the runner carries ciphertext (section 4a).
- [ADR-094](094-rights-profiles-and-agent-roles.md) §4: the `summary`, the evidence and the findings of
  `review.verdict` and `security.report` are sealed by the guest and checked and written by the party D-538-3 names,
  with the last steps of P7; the runner keeps its checks on the metadata (section 4a).
- [ADR-089](089-sessions-read-like-their-human.md) (§2, §5 and the consequences),
  [ADR-097](097-process-analysis.md): with the last steps of P7 the central executor evaluates and answers the
  platform read tools of a session on a platform device and seals the answer under the session key, so what a
  session read is plaintext in its guest and not on the runner device; the read scope stays as decided, with the
  condition that the session's device is assigned to the workgroup (section 4a).
- [ADR-038](038-runner-subagent-control.md) (the initial prompt, the final text and the forwarded reads),
  [ADR-088](088-full-subagents-and-limits-as-settings.md): the prompt of a child, each further instruction and the
  child's answer are sealed between the parent's guest and the child's guest with the last steps of P7; the runner
  starts, resumes and ends the child and no longer builds the prompt or reads the final text, and the central
  executor answers the forwarded reads (section 4a).
- [ADR-080](080-test-runs-as-operations.md) §1 and §3: the runner joins duplicate requests by a digest the guest
  hands it; the central executor seals the logs of test runs, and the parameters and results of `test.run` are
  sealed between the guests, with the last steps of P7 (section 4a, D-538-3).
- [ADR-012](012-operations-contracts-and-idempotency.md) (the runner's formal checks on plaintext): for the sealed
  parameters of `workvm.*`, `test.run`, `browser.*` and `subagent.*` the session's guest makes them, with the last
  steps of P7 (section 4a).
- [ADR-351](351-agreements-with-people-on-the-platform.md) (§5 and the consequences): the text of `person.request` is sealed by the guest,
  and the party D-538-3 names writes the `task.meta` event, with the last steps of P7 (section 4a).
- [ADR-390](390-work-vm-size-from-the-script.md), [ADR-552](552-tests-of-public-repositories-run-on-github-actions.md),
  [ADR-655](655-full-suite-after-review-1.md) §3 and §4: with the last steps of P7 the session's guest reads the size
  declaration and makes the refusals and the hold, and hands the runner the outcome; the runner no longer reads the
  script or the command, and the central executor answers `review` for the CI controller's hold (section 4a).
- [ADR-631](631-a-task-moves-off-a-device-short-of-room.md) (§7 with addendum item 5, §8): the prompt, the
  instructions and the answer of a remote child are sealed between the two guests, and the workspace copy of a
  handed-over test run and the head archive of a handed-over CI check are not sealed or opened by a runner with the
  workgroup key, with the last steps of P7; which device runs them stays as decided there (section 4a).
- [ADR-640](640-business-agent.md) §4.1 and [ADR-101](101-agent-vault.md) (both Proposed): an operation that uses a
  credential - `report.mail` with the mailbox record, every tool that uses a vault item - is executed by the central
  executor for sessions on platform devices, never by the runner (section 4).
- [ADR-465](465-operator-profiles.md): the platform profile no longer installs the `login` extra and Chromium;
  `GUEST_OPERATOR_ROOT` stays.
- [ADR-470](470-platform-key.md) §2 and §3: from P5 new secrets are sealed for the central platform key (section 5),
  a second key family whose epochs are wrapped only for certified devices named in a central certificate; the
  platform key of ADR-470 stays for reading until the strip (P6), and from P5 nobody seals a `CK` for its epochs.
  The
  epoch rule (§2), the usable rule (§3) and the sealing of `CK` by holders of their own source (§3) apply to the
  central family unchanged.

## Consequences

- The rule [E-62](../KONZEPT.md#e-62) is new, with an open deviation in [part D](../KONZEPT.md#d-offen) until P7
  (the credentials leave the runner devices with P6, the readable session content with P7 - with its last steps, when
  the read tools and the content of the operations have moved as well, and for the dedicated Macs with a step of
  their own after P7, section 4a);
  [05-runner.md](../spec/05-runner.md) §1.3, §2.5a, §2.5b, §2.6, §6, §8, §10, §11, §12, §13, §16 and §17 describe today's state until their
  packages change them.
- Model traffic of every platform session passes the central executor's host, from P4 the workspace transfers and,
  with option (a) of D-538-3, from P7 all session content (prompts, events, checkpoints): its bandwidth and
  availability become a limit of the platform (more than one central executor, section 1).
  No second central executor now: by D-538-2 as changed on 2026-12-16 the central executor runs only on the hub host, and a second one would be a new decision of the owner (answered on 2026-12-16 by the orchestrator under the owner's delegation of that day).
- New platform devices need neither Claude Code nor Chromium once P6 is done; until then the existing install steps
  stay for the devices that still run the old path.
  New runner devices added before P6 take these steps under the owner's exception of 2026-12-16 (section 6), with no operator secret file or setting and with `LOGIN_AUTOMATION=off`.
  Devices of an organization keep their install steps until
  D-538-1.
