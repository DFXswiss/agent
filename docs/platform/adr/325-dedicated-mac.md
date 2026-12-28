# ADR-325: Dedicated Mac – a session orders a whole physical Mac mini like a work VM; erased and set up again before the next task

Status: Accepted (2026-11-26) · Decision of the client · Specification: `docs/platform/spec/17-dedicated-mac.md`
Superseded in part by [ADR-538](538-a-runner-is-only-hardware.md) (2026-12-03, rule E-62): §6a: the operator's MDM connector (`MAC_MDM_COMMAND`) runs in the central executor, not on the Mac controller of the platform; the controller asks it for the erase of its box and keeps the DFU restore (§2, P4).
Amended by [ADR-1106](1106-whole-mac-mini-booked-24-hours-per-workgroup.md) (2026-12-14, rule E-86): while the hub switch `mac_booking` is on, a Mac is booked by a workgroup for at least 24 hours (macOS licence, section 3A(ii)), charged for at least 24 hours, held by one session of the workgroup at a time and moved between its sessions without an erase.
§2 (durations, scope) and §5 (idle, session end, task close) do not apply to such a booked Mac, which is erased only when its booking ends.
Amended by [ADR-820](820-a-device-decides-nothing.md) (2026-12-21, rule E-76, work package WP-00): §2 and §5: the idle release, the wait for a free box and the lost box are the hub's `idle.mac_s`, `queue.mac_s` and `idle.mac_lost_s` - the device state's `decisions`, which the hub stores per device; the device holds no default of its own.

- [KONZEPT](../KONZEPT.md): [E-08](../KONZEPT.md#e-08), [E-05](../KONZEPT.md#e-05), [A5](../KONZEPT.md#a-5), [Idee 35](../KONZEPT.md#k-idee-35), [Idee 46](../KONZEPT.md#k-idee-46)
- Deviates from DESIGN.md: no

## Context
The client, 2026-11-26, verbatim:

> "ich will also dass ein clanker auf agent nicht nur ubuntu vm bestellen kann sondern auch eine dedizierte m6 MacMini
> Kiste"

Some work needs real Apple hardware with its own macOS, not a Linux VM: Xcode, the iOS simulator, code signing,
notarisation tooling, macOS UI tests, Apple-silicon performance, an own macOS VM.
A dedicated Mac is the same idea as
a work VM ([ADR-059](059-work-vm-on-request.md)) – requested through an operation, everything allowed inside (E-08),
temporary, visible, billed to the second – except that the unit is a whole physical device of a stock of Macs the
operator released for this purpose.

Built and reused (nothing of it is built twice):

- What: request/release as operations, formal checks, hub registration, audit of the operation
  - From: ADR-012, ADR-059 decision 2
  - How the Mac uses it: `mac.request`, `mac.release` are operation types like `workvm.request`/`.release`
- What: commands, files, jobs, logs
  - From: ADR-059 decisions 6 and 9, 13-work-vm.md §3, §5, §12.3
  - How the Mac uses it: the five work VM tools with `target: "mac"`; the job helper `workvm-job` in a macOS build speaks the same protocol; `agent_runner.workvm.jobs` and `.sync` unchanged; the same `workvm.run` record per command
- What: waiting instead of refusing, FIFO queue, `pending` and the ping
  - From: ADR-059 decision 11, ADR-075 §7
  - How the Mac uses it: the request waits for a free Mac (`MAC_QUEUE_SECONDS`) with a message that names its place
- What: lifetime: release, idle, session end, task closed, credit
  - From: ADR-059 decision 8, ADR-080 §4/§5
  - How the Mac uses it: the same teardown reasons, plus `expired` (the requested duration)
- What: runtime to the second, attribution
  - From: ADR-062, 12-billing.md §4
  - How the Mac uses it: `<area>/billing_vms.py:VMS` with `vm_kind` `mac`, price-list size `mac`
- What: device capacity in the heartbeat, device overview
  - From: ADR-075 §2
  - How the Mac uses it: optional counters `macs_total`, `macs_free`, `macs_assigned`, `macs_erasing`
- What: rights profiles
  - From: ADR-094
  - How the Mac uses it: both types class `run`; the tools stay bound to the type they stand for
- What: remote screen for the owner
  - From: ADR-106 (`vnc.open`, `agent-platform vnc`)
  - How the Mac uses it: the Mac's own Screen Sharing as a `Screen` of that block, target `{kind: "mac", id: <session>}`, only for the task owner
- What: one admission per device by free resources, no fixed caps
  - From: 05-runner.md §3.8, `<area>/capacity.py` (`USAGE`, `RECLAIM`)
  - How the Mac uses it: a box holds no RAM of the controller (`USAGE` empty, `RECLAIM` 0); its resource is the stock, counted by `REPORT`; no fixed number

## Decision

### 1. What a dedicated Mac is
- A **box** is one physical Mac mini (target model: M6) in the **stock** of an execution device, the box's
  **controller**.
  The operator adds it with `agent-runner mac add` (name, address on the controller's private link,
  model, chip, CPU, memory, disk, erase method).
  Only boxes added this way are ever handed out – "released for this
  purpose" is exactly membership in the stock.
- A **dedicated Mac** (`mac_id` = `mac-<8 hex>`) is one allocation of one box to one task (scope `task`, the default
  for a main session) or to one session (scope `session`; a subagent always gets scope `session`, as for work VMs,
  because the Mac's `/workspace` mirrors one workspace).
  **Exclusive**: a database rule allows at most one live
  allocation per box, per task and per session.
- **The box is not an execution device and holds no platform key.**
  The session has administrator rights on it
  (E-08: "everything allowed, also admin and Xcode"), and an administrator reads every file of the machine; a box that
  held a device key would hand the workgroup keys of the device to the session.
  The runner of the controller steers
  the box from outside over SSH with a key only the runner holds (in its store, never on the box and never in the
  session); the box holds only the public half.
  The session holds no credential (as ADR-059 decision 5).

### 2. Ordering and waiting
- `mac.request {purpose, duration_minutes?, scope?}` – the purpose (1–500 characters) is shown in the task, the
  duration (15–10080 minutes, default 240) sets `until`.
  A request of a scope that already holds a Mac returns it
  (`created: false`) and extends `until` to at least now + duration.
- Without a free box the request **waits** FIFO (the operation stays `executing`, the MCP call answers `pending`, the
  session gets the `operation.finished` ping) and the task shows a `mac.state` `waiting` entry with the place in the
  queue and the reason (`all_assigned`, `erasing`, `no_stock`).
  There is no fixed cap per task, owner or organization
  (A5); only the stock limits.
  After `MAC_QUEUE_SECONDS` (default 3600 s: one erase cycle fits, including the
  operator's confirmation of the new host key, §7, when the operator answers within it) the operation fails
  `timeout` (retryable) with the message "No dedicated Mac became free in time …".
  A device without a stock answers
  `workvm_unavailable` at once (the code of a machine this device cannot offer, with its own message), a used-up
  organization credit `credit_exhausted`.
- The box is booked in one transaction with its allocation (the row lock of the oldest free box, `SKIP LOCKED`), so
  two requests never get the same box.

### 3. Working on it
- **Fresh account per allocation**: the runner creates the macOS administrator `agent-<8 hex>` for the allocation
  (`sysadminctl -addUser … -admin`, random password the runner keeps in memory only for the VNC hand-over; never
  shown to the session), `/workspace` owned by it.
- The work VM tools take `target: "mac"`: `workvm_exec`, `workvm_output`, `workvm_kill`, `workvm_status`,
  `workvm_sync` run on the session's dedicated Mac through the same job helper protocol (`workvm-job` built for macOS:
  `launchd` job per command, output files, `wait`/`kill`/`list`/`apply`/`pack`), the workspace mirrored into
  `/workspace` before a command.
  Commands run as the allocation's administrator (`sudo` without password inside), with
  internet, Xcode and everything else (E-08).
  No implicit Mac: a call without a Mac answers `not_found` "No dedicated
  Mac: request one with mac.request."
  Test runs on the Mac are commands (`xcodebuild test …`); every one is a
  `workvm.run` record with its complete log like a work VM job.
  Since [ADR-3022](3022-what-the-hub-stops-keeping.md) no command on the Mac is recorded; `mac.state` stays.
- `workvm_browse` and the platform browser stay Linux (the session uses Safari or a Playwright script on the Mac
  through `workvm_exec`).

### 4. Remote screen for the owner (ADR-106)
The box's own Screen Sharing (RFB on the box's loopback, the allocation's account) is a screen of the VNC block:
`vnc.open {kind: "mac", id: <session>}` (`agent-platform vnc --mac <session>`) opens the dedicated Mac that session
works on, while it is assigned, **only for the task owner** and, since 2026-12-27, the owner's own agent (ADR-106 section 3b) – never another member; the
connection ends when the Mac is released.
The tunnel, its end-to-end encryption and the one-time password are those of
ADR-106; the runner switches Screen Sharing on with that password (`agent-mac screen-start`) and reaches
`127.0.0.1:5900` of the box over its SSH connection (`agent_runner.mac.screen`).

### 5. Release
- Reasons: `released` (`mac.release`), `idle` (no call and no running job for `MAC_IDLE_SECONDS`, default 3600),
  `expired` (`until` passed; a running job does not keep it), `session_ended` (scope `session`; scope `task`: no
  session of the task active), `task_closed`, `credit_exhausted` (platform device, the organization's credit is used
  up: a Mac cannot be paused like a VM, so it is released), `failed` (the box stopped answering for
  `MAC_LOST_SECONDS`).
  A runner restart keeps the allocations (the box keeps the work; nothing is resumed, it simply
  still runs) and reconciles them against the sessions.
- At release the runner records the open runs (`lost` for a running job), keeps their logs, writes `mac.state`
  `released` with the runtime and puts the box into **erasing**.
  The allocation ends there; billing ends there.

### 6. Erase and set up again before the next task
A released box is **never** handed out again before it was completely erased and set up again: no file, account,
keychain item, process, launch agent, profile or log of the former task, no workgroup data.

**Way 1 – MDM (production)**, through the platform's MDM interface (§6a).
Requirements: the boxes are in Apple Business
Manager (ABM), assigned to the MDM server (Automated Device Enrollment, ADE: supervised, the enrollment profile not
removable), the MDM holds the bootstrap token and the Activation Lock bypass code, Ethernet.
Steps:
1. The runner clears Activation Lock through the MDM and sends **`EraseDevice`**, which on Apple silicon with macOS
   12+ is **Erase All Content and Settings** (EACAS): the data volume's keys are destroyed, the signed system volume
   stays.
   An administrator on the box cannot stop it: the profile is not removable and the bootstrap token lives at the
   MDM.
2. The box reactivates, restarts and re-enrolls by ADE.
   The ADE profile of the stock (`EnrollmentSettings`: 
   `await_device_configuration`, every skippable Setup Assistant pane skipped, the hidden administrator `agentctl`
   created by the MDM with `AccountConfiguration`, then `DeviceConfigured`) lets Setup Assistant run through without a
   click as far as macOS allows.
   The MDM then installs the **agent package** (`InstallEnterpriseApplication`, a signed
   `.pkg`): the runner's public key for `agentctl`, Remote Login only on the private link, Screen Sharing (off until
   a screen is offered), the macOS job helper, a new generation, Xcode command line tools (Xcode itself from a cached
   `.xip` of the operator), Wi-Fi off by a restriction profile.
3. The runner verifies before the box becomes free (§7) and records the erase (`runner.mac_erase`).
   Duration: EACAS takes minutes; the whole cycle (erase, reactivation, enrollment, agent package, Xcode tools) is
   expected at **15–30 minutes** per box (to be measured in the live test; `mac erase` and `mac list` print the times).

**Way 2 – without MDM, and the emergency path**: **DFU restore from the controller** (§6b).
Duration: restore 20–40
minutes; without an MDM the operator then finishes Setup Assistant (about 5 minutes) and runs
`agent-runner mac ready <box> --host-key SHA256:...` (§7), with an MDM the box enrolls by ADE and continues like way 1.

### 6a. The platform's MDM interface (addendum of the client, 2026-11-26)
DFX has neither ABM nor an MDM today; only Apple Configurator (`cfgutil`) is in use (dfx256 was set up again by DFU on
2026-11-23).
The client confirms that ABM and an MDM are needed and decides: erase and set-up go through an **MDM
interface of the platform (an adapter), not bound to one product**; the adapter is built with a double, the real
connection follows once ABM and the MDM exist.

The interface (`agent_runner.mac.mdm.Mdm`) is what the platform needs from any MDM:

- Method: `devices()`, `device(serial)`
  - MDM side: device list and status: enrolled, enrolled at, last check-in, ADE assignment, the Setup Assistant pane a box waits on, installed packages
- Method: `clear_activation_lock(serial)`
  - MDM side: clear Activation Lock with the bypass code the MDM escrowed, so the erased box reactivates
- Method: `erase(serial)`
  - MDM side: `EraseDevice` (EACAS on Apple silicon; needs the bootstrap token)
- Method: `command(serial, id)`
  - MDM side: the state of a command: `queued`, `acknowledged`, `error`, `not_now`
- Method: `install_package(serial, package)`
  - MDM side: install the agent package (`InstallEnterpriseApplication`)

Re-enrollment by ADE and the click-free set-up are configuration at the MDM and in ABM, not commands: the ADE profile
`EnrollmentSettings.profile()` lists what it must say.
`MdmEraser` runs the erase over any `Mdm`: Activation Lock,
`EraseDevice`, the command acknowledged, a new enrollment after the erase, the agent package installed, then the
verification of §7.
A box that waits on a pane reports `setup` with the pane's name; a command error, a box the MDM
does not know or that is not assigned by ADE, or no enrollment within 2 hours is `failed` with the reason.
The state
of a running erase is kept in the runner store, so a restart continues it.

The adapter that ships, `CommandMdm`, calls the operator's **connector** (`MAC_MDM_COMMAND`): a small program per
product that talks to that MDM's API and answers one JSON line per verb (`devices`, `device`, `clear-activation-lock`,
`erase`, `command`, `install`; the closed answer shapes are in the specification).
The runner checks every answer
against its shape; a product adapter in Python may replace the connector later without touching `MdmEraser`.
The
double (`tests/platform/runner/mac/mdm_double.py`) behaves like an MDM with ADE: commands queued and acknowledged at
the next check-in, re-enrollment after the erase, optionally a pane that needs a click, failures per verb or command.
`agent-runner mac devices` lists the MDM's devices with the box of the stock that has each serial.

**Assessment of the two ways to an MDM** (prices as published in November 2026, to be confirmed by quote):

- Commands needed (EraseDevice, Activation Lock bypass, ADE, AccountConfiguration, InstallEnterpriseApplication)
  - Hosted MDM with API (Jamf Pro / Jamf Now, Mosyle, Kandji/Iru): all three support them; the API exposes erase, device status and app/package deployment (Jamf Pro API, Mosyle API, Kandji API)
  - Self-hosted open source (NanoMDM on agent): NanoMDM sends every raw MDM command; ADE profiles with NanoDEP, SCEP with an own SCEP server, package hosting own
- APNs MDM push certificate
  - Hosted MDM with API (Jamf Pro / Jamf Now, Mosyle, Kandji/Iru): requested by the vendor through its CSR signing; renewed yearly in the vendor's console
  - Self-hosted open source (NanoMDM on agent): needs a CSR signed by an MDM vendor certificate (e.g. via mdmcert.download) or an own Apple Developer Enterprise account; renewed yearly by the operator – a missed renewal strands every box
- Operations
  - Hosted MDM with API (Jamf Pro / Jamf Now, Mosyle, Kandji/Iru): none on agent; the vendor runs availability, check-in, certificate rotation
  - Self-hosted open source (NanoMDM on agent): a public HTTPS endpoint (check-in and command URLs), a database, SCEP, backups, monitoring, updates of NanoMDM/NanoDEP – a further critical service on agent
- Costs
  - Hosted MDM with API (Jamf Pro / Jamf Now, Mosyle, Kandji/Iru): Jamf Pro about USD 12.50 per Mac per month in its business bundle, minimum quantities; Mosyle Business free up to 30 devices, Premium about USD 1 per device per month (Fuse about USD 3); Kandji/Iru by quote, about USD 4–6 per device per month, minimum 25 devices
  - Self-hosted open source (NanoMDM on agent): no licence; operator time and the hosting of the endpoint
- Risk
  - Hosted MDM with API (Jamf Pro / Jamf Now, Mosyle, Kandji/Iru): dependency on a vendor, API limits
  - Self-hosted open source (NanoMDM on agent): security of the MDM itself (whoever controls it can erase and install on every box), all Apple protocol details in our hands

**Recommendation: a hosted MDM with an API, Mosyle Business first** (lowest price per box for a small stock, an API with
erase and device status, ADE and Activation Lock bypass included); Jamf Pro is the fallback when the API of the lower
tier does not reach the needed commands.
NanoMDM is not recommended now: it adds a public, critical service with yearly
certificate care to agent for a stock of a few boxes.
The interface keeps the choice open – a change of product is a
new connector.

**Return to Service** (Apple's way to erase and set up again by one MDM command with a Wi-Fi/Ethernet profile) is
confirmed for iPhone and iPad; for Mac it is **unconfirmed**.
For Mac, Apple documents **Auto Advance** together with an
MDM-initiated Erase All Content and Settings (macOS 12.1 and later): with Automated Device Enrollment the erased Mac
re-enrolls during Setup Assistant and advances through it – the ADE profile of the stock enables it.
The live test with the first box decides whether
`EraseDevice` plus ADE runs through without any click.
If a click remains, the box reports `setup` with the pane, and
the platform offers the box's screen to the owner of the stock over the VNC block (`Deps.offer_screen`, ADR-106).
The
box's own Screen Sharing does not run during Setup Assistant, so that screen needs a KVM over IP on the box's HDMI
port (e.g. PiKVM) – named in the hardware list; until the KVM is there the operator clicks locally and runs
`agent-runner mac ready <box> --host-key SHA256:...`.
Even a set-up without any click ends with that one operator step:
the confirmation of the box's new host key (§7).

### 6b. Emergency path: DFU restore from the controller
For a box that no longer starts or whose MDM erase failed, the controller – an Apple-silicon Mac with a USB-C cable to
the box's DFU port – restores macOS completely: `macvdmtool dfu` (open source, no Apple service) restarts the box
into DFU, `cfgutil --format JSON list` waits until the box's ECID shows up (so the restore never hits another device),
`cfgutil --ecid <ECID> restore` installs the newest macOS.
This erases everything including the system volume and
works whatever an administrator did on the box.
The way exists without MDM (Apple Configurator is free).

- It is a **platform operation of the controller**: the device request `mac.restore {box}` (`agent-platform mac
  restore --device … --box …`), sealed like every device request; only the users in the device's `MAC_OPERATORS` may,
  anyone else is answered `forbidden`.
  The operator's command line has the same as `agent-runner mac restore <box>`.
- **Automatic**: a failed MDM erase of a box cabled for DFU (`agent-runner mac add --ecid`) falls back to the restore
  by itself.
- After the restore, with an MDM the box enrolls by ADE and continues like way 1; without one the operator finishes
  Setup Assistant; either way the operator then runs `agent-runner mac ready <box> --host-key SHA256:...` and the
  verification of §7 decides.

Rejected as erase: a fresh account per allocation alone (an administrator can leave launch daemons, profiles,
keychain items and files outside its home), deleting the account, a "reset script" on the box (runs under the control
of what it should remove).

### 7. Verification before the next allocation
The box becomes `free` only when all of these hold, else it stays `failed` with the reason for the operator (or
`setup` while its new host key waits for the operator's confirmation, below):
- the erase was confirmed by its source: the MDM's command status `Acknowledged` and a new enrollment after it (way 1),
  or the runner's own restore exit status (way 2);
- the box's SSH host key differs from the one before the erase (an erase creates new host keys), and the operator
  confirmed the new key: the runner pins it only when its fingerprint matches the one the operator read on the box
  itself (`agent-runner mac ready <box> --host-key SHA256:...`, from `ssh-keygen -lf
  /etc/ssh/ssh_host_ed25519_key.pub` on the box's screen).
  The answer of `ssh-keyscan` on the box's address alone is
  never pinned; until the confirmation the box waits in `setup` with its screen offered over the KVM as in §6a (until
  the KVM is there the operator reads the fingerprint locally), and a key that does not
  match the confirmed fingerprint leaves the box `failed`;
- the box's **generation** (`/var/db/agent-mac/generation`, a random value the bootstrap package writes once at the
  first boot) is new;
- no account but `agentctl` and Apple's own exists, `/workspace` does not exist, and the helper answers its
  `selftest`;
- no listener of Screen Sharing (port 5900) is bound to an address other than the box's loopback, unless the box's
  pf anchor `com.apple/000.agent-mac.screen` is in force (pf enabled, ports 5900 and 3283 dropped on every interface
  but `lo0`, the anchor applied: the main ruleset evaluates `com.apple/*` first and before any `pass quick`, and the
  anchor is the first child of `com.apple`).

### 8. Network of a box
Like a work VM, a box reaches the internet only through the controller's Cloudflare tunnel, never with the site's
address (ADR-059 addendum 3): the box is cabled only to the controller (Thunderbolt Bridge or a USB-C Ethernet
adapter of the controller), not to the site's network; the controller forwards and translates the box's traffic only
out of the tunnel interface (`utunN`) and blocks private, link-local, loopback and the controller's own addresses (pf
anchor `com.apple/001.agent.mac`, fail-closed like the work VM anchor).
Wi-Fi is switched off by the MDM restriction
(way 1); with way 2 the box gets no Wi-Fi password, and an open network in reach is a remaining risk named in the
runbook.

### 9. Capacity
A box is a resource of its own: a box allocated to a task is out of the shared pool for the time of the allocation and
of its erase; it holds no RAM of the controller, so the device admission (05-runner.md §3.8) of work VMs and workgroup
VMs is not affected (`USAGE` empty, `RECLAIM` gives nothing back), and there is no fixed number of Macs.
The heartbeat reports
`macs_total`, `macs_free`, `macs_assigned`, `macs_erasing`; the hub keeps them with the device's capacity and the
device overview shows them.
A box is never shared and never runs work VMs of others while it is out of the pool.

### 10. Visible and billed
- In the task: `mac.state` events (`waiting`, `assigned`, `released` with purpose, box name, model, chip, size,
  `until`, reason and runtime) and the `workvm.run` records of every command (`workvm_id` = the `mac_id`); the
  operation cards of `mac.request`/`mac.release`.
  Since [ADR-3022](3022-what-the-hub-stops-keeping.md) the commands are not recorded; the `mac.state` events and the operation cards stay.
- In the device overview: the counters of §9; `agent-runner mac list` for the operator (box, state, since, task,
  erase times).
- In the audit: the operations `mac.request`/`mac.release` (registration and transitions), and the runner's log lines
  `runner.mac assigned|released|erase_started|erased|erase_failed`.
- Billing: runtime to the second from assignment to release, `vm_kind` `mac`, price-list size `mac` (a price per box
  hour); erase time is not billed (device overhead, like pool time).

### 11. Parity
Web (operation cards, chat items, device overview), `agent-platform` (`session mac --session`) and MCP
(`request_operation` with the new types, `target` of the tools, the rules text) offer the same.

## Consequences
- Real Apple hardware for a session without a credential in the session and without a device key on the box.
- Every allocation costs one erase cycle (15–30 minutes with MDM); a stock of `n` boxes serves at most `n` tasks at
  once, more wait.
- Every erase also needs one operator step: the confirmation of the box's new host key read on the box itself (§7),
  through its screen (KVM) or locally; until then the box waits in `setup`.
- Hardware and Apple services needed for production (also in the specification §10): the Mac minis, cabling to the
  controller (a free Thunderbolt/USB-C port per box, plus a DFU cable for way 2), Apple Business Manager with the
  boxes assigned, an MDM server (self-hosted open source such as NanoMDM with an APNs MDM certificate from Apple, or a
  commercial one with an API), Xcode `.xip` cached by the operator, the Apple licence terms for macOS on Apple hardware
  (one user at a time per box: met by exclusivity).
- A box between allocations is idle hardware; letting a free box carry work VMs of the controller (a keyless
  satellite) is possible later and not part of this decision.
  Reading of the order "a Mac falls out of the shared VM
  pool for the time of its allocation": the box is booked in the device's admission and capacity for that time and
  cannot be used by anyone else; whether free boxes shall also run work VMs is a question for the client (open point
  of the pull request).

## Alternatives considered
- **The box as an execution device of the platform** (runner with device keys on the box, leaving the VM pool while
  allocated): the session's administrator would read the device's keys; after every erase the device would need a new
  enrollment with the operator's root signature and new key wraps by key holders – not unattended.
  Rejected.
- **A macOS VM on a platform Mac instead of a box**: Apple allows at most two macOS VMs per Mac, no Apple ID features
  and no nested virtualisation; the client asked for the whole box.
- **Erase by a fresh account only**: see §6.
- **Session without exclusivity (several tasks on one box)**: administrators would see each other.
  Rejected.

## Deviation from DESIGN.md and the concept
None beyond ADR-059 ([KONZEPT §10](../KONZEPT.md#k-10) is superseded for the requested machine; here the machine is a
physical Mac).
Rules applied: [E-08](../KONZEPT.md#e-08) (everything is allowed in the requested machine),
[E-05](../KONZEPT.md#e-05) (a missing precondition is triggered: the request waits), [E-10](../KONZEPT.md#e-10) (free
Cloudflare plans only), [A5](../KONZEPT.md#a-5) (no fixed number; settings with generous defaults),
[idea 35](../KONZEPT.md#k-idee-35) and [idea 46](../KONZEPT.md#k-idee-46) (hardware as a resource, runtime to the
second).
KONZEPT.md itself is not changed.
