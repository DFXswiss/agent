# 17 Dedicated Mac (ADR-325)

Decision of the client of 2026-11-26 (ADR-325): besides a Linux work VM, a session can order a dedicated Mac, a whole
physical Mac mini of a stock of boxes the operator released for it.
This chapter is binding for the runner (area
`agent_runner/mac/`), the box's bootstrap package (`images/mac/`), the contracts, the hub and the web.
It builds on
13-work-vm.md: wherever this chapter says nothing, the rule of the work VM holds.

A macOS VM on any runner device for unattended iOS release builds, which complements the dedicated Mac and replaces nothing of it, is proposed in [ADR-2240](../adr/2240-a-macos-vm-as-a-further-vm-kind.md) (2026-12-23).

## 1. Terms
- **Box**: one physical Mac (target model Mac mini M6) in the **stock** of one execution device, its **controller**.
  ID `mb-<8 hex>`, a name of the operator (`^[a-z][a-z0-9-]{0,31}$`), its address on the controller's private link,
  serial number, model, chip, CPUs, memory and disk, and its **erase method** (`mdm` or `restore`).
- **Dedicated Mac**: one allocation of one box to one task (scope `task`) or one session (scope `session`).
  ID
  `mac_id` = `mac-<8 hex>`.
  A subagent always gets scope `session` (as for work VMs: `/workspace` mirrors one
  workspace).
- **Account**: the macOS administrator `agent-<8 hex>` created for one allocation; every command runs as it.
- **Controller account**: `agentctl` on the box, the only account the runner logs in with (SSH key of the runner).

## 2. Operations (03-api.md §9, ADR-012)

| Type | Params | Result | Dedupe |
|---|---|---|---|
| `mac.request` | `{purpose: 1–500, duration_minutes?: 15–10080 (default 240), scope?: "task"\|"session"}` | `{mac_id, state: "assigned", scope, box, model, chip, cpus, memory_gib, disk_gib, account, until, created, ready_ms}` | none (idempotent: the Mac of the scope is returned with `created:false` and `until` extended to at least now + duration) |
| `mac.release` | `{scope?: "task"\|"session"}` | `{released, mac_id?}` | none (nothing to release is `released:false`) |

- Class `run` (ADR-094) for both; the work VM tools with `target: "mac"` stand for `mac.request` in a profile.
- Waiting (no cap per task, owner or organization, A5): without a free box the request waits FIFO per device, at most
  `decisions.queue.mac_s` (default 3600), and writes `mac.state` `waiting` with its place (`position`, 1 = next) and the
  reason (`all_assigned`, `erasing`, `no_stock`) whenever one of them changes; the MCP call answers `pending` after
  20 s and the `operation.finished` ping follows.
  At the end of the wait: `timeout` (retryable) and `mac.state`
  `released` with reason `timeout`.
- Errors: no box in the stock (all retired or none added) → `workvm_unavailable` with the message "This execution
  device has no dedicated Macs in its stock …"; used-up credit on a platform device → `credit_exhausted`; the box could
  not be prepared (account) → `upstream_error` (retryable) and the box is erased; the Mac of the scope is being
  released → `timeout` (retryable).
- Exclusive: the oldest free box is booked together with the allocation in one transaction (`SELECT … FOR UPDATE SKIP
  LOCKED`); the unique partial indexes `mac_box_live`, `mac_task_live`, `mac_session_live` refuse a second live
  allocation of a box, task or session.
- Audit: the operation records (registration and transitions at the hub), the `mac.state` events (task log), the
  runner's log lines `runner.mac assigned|released|erase_started|erased|erase_failed|setup_needed|prepare_failed`
  and, for the operator's `ready`, `runner.mac ready_refused|erase_continued`.

## 2a. Booking by a workgroup (ADR-1106, rule E-86)

While the hub switch `mac_booking` is on and the runner announced `mac.booking`, a dedicated Mac is a booking of the workgroup, not an allocation to a task or session; sections 2 and 5 then apply only where this section says nothing.

- **Minimum:** a booking lasts at least `minimum_hours` (24, the leasing minimum of the macOS licence, section 3A(ii); a price list may set more with `mac_minimum_hours` of ADR-1085).
  Its end `ends_at` is the request's duration from the start, never before the minimum period ends: the hub keeps the longest requested duration of the requests and members that booked or took the booking (`duration_minutes`, hub migration `20261214170512_mac_booking_duration`) and counts it from the start.
  Every pass of the hub's expiry job voids each `pending` booking whose creating `mac.request` ended `expired` or `failed`, as the end of that request does.
- **Hub:** `hub.mac_booking` (one live booking per workgroup, made by a `mac.request` or by a member, `booked_by`; `pending` until its box is assigned, then `active`, `ended` or `void`); migration `20261214091252_mac_booking`.
  `hub.mac_booking_holder` records who holds it: one row per hold with its number `seq`, given by a `mac.request` or by a member (`assigned_by`), ended with `moved`, `released` or `ended`.
  The hub also ends a hold with `session_ended` (the holding session ended, `agent_hub.sessions.transitions.record_all`) or `task_closed` (its task closed, `agent_hub.sessions.taskstate.close_tasks`).
  It ends one with `request_failed` when the `mac.request` that took the hold failed or expired (`agent_hub.macbooking.outbox.operation_ended`, the expiry job's `void_bookings`).
  These three reasons came with the migration `20261225070813_mac_booking_holder_end_reasons`.
- **Registration:** the runner names the duration in plaintext (`mac_booking: {duration_minutes}`); the hub answers the order `mac_booking: {booking_id, ends_at, minimum_hours, holder_seq}` for `mac.request` and `{booking_id}` for the holder's `mac.release` (`agent_hub.macbooking.registration`).
  A `mac.request` of a session on another device than the box's controller is `rejected` `workvm_unavailable`, and so is one while the booking is `pending` on the `mac.request` that created it (asked again once it ended).
  The answer names which refusal it is (`mac_booking_refused`: `elsewhere` or `pending`) to a runner that announced `mac.refusal`, and the session reads a sentence of its own for each (`agent_runner.operations.failures.MAC_REFUSALS`, contracts/changes/MAC-BOOKING-REFUSED.md).
- **Placement:** while the switch is on and a workgroup has a live booking, the scheduler prefers the booking's device for the workgroup's new and resumed sessions (`agent_hub.scheduler.load.inputs`), so each of its agents can take the Mac; an operator's chosen device still wins.
- **Runner:** the allocation has scope `workgroup` with `booking_id`, `minimum_until`, the holder (`holder_session_id`, `holder_task_id`) and the number of the hold it carried out (`holder_seq`); migration `20261214091253_mac_booking`.
  The device state's `mac_bookings` leaves out a booking still `pending` on the `mac.request` that created it.
  An entry of a member's booking without a box here books a free box for its holder (`Macs.follow`).
  It books one only while no `mac.request` waits for a box and its `ends_at` has not passed.
  A box of such an entry that cannot be prepared is erased, and the reconcile step goes on; the next desired state books again.
  A holder with a number above `holder_seq` gets the Mac as by a request; a stale number, a holder of another workgroup or a session not on this device changes nothing.
  A `mac.request` order whose number is not above `holder_seq` gives the Mac to no session but its current holder, also while nobody holds it: it fails retryable `timeout`.
  A guest from before ADR-1106 gets the scope `task` in `workvm_status`, because it knows no scope `workgroup`.
  A request of another session of the workgroup moves the Mac: the previous holder's running jobs are ended and recorded, `mac.state` `released` with reason `moved` for it and `assigned` with reason `moved` for the new holder; the box keeps its account and files and is not erased.
  `mac.release`, the end of the holder's session and the close of its task only end the hold.
  The tool calls reach the Mac only from its holder.
- **End:** the runner ends the booked Mac at its `until`: the booking's `ends_at` as the device state's `mac_bookings` names it (earlier after a member's end, later after the hub moved it to the start), never before `minimum_until`; a booking the section no longer lists ends once its minimum period passed.
  A booking a member cancelled while it waited for its box is no longer listed, so the runner books no box for it and nothing is charged.
  A box the runner had already booked and handed to the holder before the cancel reached it is an actual allocation: it stays until its minimum period passed, like every booked Mac the section no longer lists, and its runtime is charged at the Mac hour as a Mac of no booking (`agent_hub.billing.mac`).
  Idleness does not end a booking; used-up credit ends it only after the minimum period; a lost box ends it (`failed`), and the next request of the workgroup, or the next desired state, books a box for the same booking, which takes over the booking's `minimum_until` and never lasts past its `ends_at`.
  The box is erased (section 6) only then.
  A box that could not be prepared is released with the reason `prepare_failed` (its `mac.state` says `failed`; runner migration `20261214200312_mac_prepare_failed`), and the next box of the booking takes over no minimum period from it.
  A `mac.request` order whose number is below the `holder_seq` of the lost box books no replacement: it fails retryable `timeout`.
- **Never another workgroup:** the hub reads a booking by the session's workgroup only; the runner's `records.set_holder` matches the workgroup and an order for a Mac of another workgroup fails `rights_denied`.
- **Members:** in the workgroup settings of the web client (`MacBookingSection`) and with `agent-platform wg mac-booking`:
  `GET /v1/workgroups/{wg}/mac-booking` (`wg:read`) shows the live booking with its newest 100 holders and whether older ones exist (`holders_truncated`), whether it can be ended now (`can_end`), the agents that can take it, the bounds of the hours and the prices;
  `POST /v1/workgroups/{wg}/mac-booking` (`wg:write`) books it for an agent for 24 to 168 hours (`409 conflict` `exists` or `no_mac`), audited `mac_booking.book`;
  `PUT /v1/workgroups/{wg}/mac-booking/holder` (`wg:write`) gives it to another agent (`409 conflict` `other_device`, or `booking_pending` while the creating request runs), audited `mac_booking.assign`;
  `POST /v1/workgroups/{wg}/mac-booking/end` (`wg:write`) ends it once the minimum period passed (`409 conflict` `minimum_not_passed` before), or cancels a member's booking that still waits for its box at once (`void`, nothing charged; `booking_pending` while the creating request runs), audited `mac_booking.end` (`cancelled`).
- **Billing:** section 9 with ADR-1106 §4 (`agent_hub.billing.mac`): the minimum period is charged once at the start (`minimum_hours` Mac hours, the Mac hour `mac_packages` × `per_package_hour`, else `per_hour.mac`).
  The meter's items inside it are not charged again, the time after it is charged at the Mac hour; all on the booking's organization, never while no price list is in force or on an organization's own device.
  A member's booking starts with the first runtime item of its Mac: towards a hub of `billing.api` 4 the runner names the booking on each item of the booked Mac (`booking_id`, every Mac item marked `names_booking`), and the hub starts and covers only the named booking (`agent_hub.billing.mac.booking_of`).
  An unmarked item, from an older runner or metered before the update, is matched by workgroup and device.

## 3. Working on the Mac (03-api.md §8.1)
- `workvm_exec`, `workvm_output`, `workvm_kill`, `workvm_status`, `workvm_sync` take the optional `target`
  (`"vm"`, the default, or `"mac"`).
  With `"mac"` the call goes to the session's dedicated Mac: its own session Mac,
  else (main session) the task's Mac.
  No implicit Mac: without one the call answers `not_found` "No dedicated Mac:
  request one with request_operation type mac.request.".
  `workvm_browse` takes no `target`.
- The job protocol is that of 13-work-vm.md §5: the box's `workvm-job` (`images/mac/files/usr/local/sbin/workvm-job`)
  wraps the work image's helper unchanged (`/usr/local/libexec/agent-mac/workvm-job-core`) and differs only in what
  macOS needs: no systemd (a detached supervisor with its PID), the command runs as the allocation's account (home,
  `zsh`, Homebrew in `PATH`, passwordless `sudo`), jobs in `/var/db/agent-mac/jobs`, the mirror's files belong to the
  account.
  The runner reads every answer as untrusted (`agent_runner.workvm.jobs`).
- Every command is a `workvm.run` record (13-work-vm.md §8) with the `mac_id` as `workvm_id`; the final record of a long
  output names its log `{bytes, kept: "machine"}`: the complete output stays on the Mac until it is released and
  erased, the hub stores no full log (ADR-080, addendum of 2026-12-12).
  Since [ADR-3022](../adr/3022-what-the-hub-stops-keeping.md) no command is recorded.
- `workvm_status` with `target: "mac"` answers `{mac, jobs}`: `mac` null or `{mac_id, state: "assigned"|"releasing",
  scope, box, model, chip, cpus, memory_gib, disk_gib, account, purpose, until, created_at, last_used_at}`.
- `workvm_sync` mirrors into and out of `/workspace` on the Mac with the rules of 13-work-vm.md §3.
- **Screen for the owner** (ADR-106, ADR-325 §4): `vnc.open {kind: "mac", id: <session>}` (`agent-platform vnc --mac
  <session>`, the session's device) – the Mac that session works on (`Macs.mac_of`), only while `assigned` and only
  when the requester is the task's owner (else `no_screen`; an agent's request `forbidden` as for every `vnc.open`).
  `agent_runner.mac.screen.mac_offer`: `MacScreen` starts Screen Sharing with the one-time password
  (`agent-mac screen-start`), joins `127.0.0.1:5900` of the box over SSH (`nc`), stops it at the end; the connection
  ends (`ended`) when the Mac is released.

## 4. The box
- **Bootstrap package** (installed by the MDM after every enrollment, or by the operator after a restore): the
  controller account `agentctl` (administrator, SSH key login only, the runner's public key from `agent-runner mac
  key`), Remote Login (SSH) on the private link only, the Xcode command line tools (`/usr/bin/python3`), the helpers
  `/usr/local/sbin/agent-mac` and `/usr/local/sbin/workvm-job` with the core helper, `/var/db/agent-mac/generation`
  (a fresh `uuidgen` at the first boot), Screen Sharing off (also at every boot, below).
  Xcode itself is installed by the session as it needs it
  (or from a cached `.xip` of the operator).
- **`agent-mac`** (root via `sudo -n`, one JSON line per answer): `probe` `{generation, accounts (UID ≥ 501), workspace,
  helper, screen_local}` (`screen_local` false when `netstat` shows a TCP listener on port 5900 bound to an address
  other than the box's loopback and the screen anchor is not in force), `account-add NAME` (`sysadminctl -addUser …
  -admin`, random password never printed, `/workspace` owned by the account, `/etc/sudoers.d/NAME`,
  `/var/db/agent-mac/account`), `screen-start` (the one-time VNC password on stdin; first `VNCOnlyLocalConnections` of
  `com.apple.RemoteManagement` and the screen anchor, then Screen Sharing for the account, on the box's loopback only:
  when the start fails, or `netstat` then shows no listener on port 5900 within 10 looks a second apart, a listener on
  port 5900 on another address while the anchor is not in force, or a check cannot run, Screen Sharing is switched off
  again and the command fails), `screen-stop`.
  The screen anchor is the pf anchor `com.apple/000.agent-mac.screen`
  (pf enabled with `pfctl -E`, the anchor dropping TCP and UDP ports 5900 and 3283 on every interface but `lo0`); it
  is in force when `pfctl -s info` says enabled, the anchor holds the drop rule for each port, the main ruleset
  (`pfctl -s rules`) has `anchor "com.apple/*"` as its first anchor and no `pass … quick` before it, and the anchor is
  the first child of `com.apple` (`pfctl -a com.apple -s Anchors`; `000.` sorts before Apple's own children) - the
  checks of the work VMs' pf boundary (13-work-vm.md 6.2) -, so the screen stays on the loopback whichever address
  macOS binds its listener to.
  The anchor and the enabled pf last only until a restart,
  while Screen Sharing stays switched on across one: the bootstrap package's LaunchDaemon
  `swiss.dfx.agent-mac.screen-off` (`RunAtLoad`) runs `agent-mac screen-stop` at every boot, and launchd starts it
  again every 10 s until a run succeeds (`KeepAlive` with `SuccessfulExit` false, `ThrottleInterval` 10), so a box
  never stays up with Screen Sharing on; the owner opens the screen again with a new `vnc.open`.
- **SSH**: `ssh -i <home>/mac/id_ed25519 -o BatchMode=yes -o IdentitiesOnly=yes -o StrictHostKeyChecking=yes -o
  UserKnownHostsFile=<home>/mac/known_hosts/<box> -o ForwardAgent=no -o ClearAllForwardings=yes agentctl@<host>`;
  the host key is pinned at a verification (§6) only when it is the key pinned before or the operator confirmed its
  fingerprint.
- **Network** (ADR-325 §8): the box is cabled only to the controller (Thunderbolt Bridge or a USB-C Ethernet adapter),
  never to the site network; the controller forwards its traffic only out of the Cloudflare client's tunnel and blocks
  private, link-local, loopback and its own addresses (pf anchor `com.apple/001.agent.mac`, fail-closed; written by
  the installation step of the live test, like the work VM's anchor).
  Wi-Fi is switched off by the MDM's restriction.

## 5. Release
- Reasons: `released` (`mac.release`), `idle` (no call and no running job for `decisions.idle.mac_s`, default 3600),
  `expired` (`until` passed), `session_ended` (scope `session`; scope `task`: no session of the task active on this
  device), `task_closed` (the desired state names the task closed), `credit_exhausted` (platform device; a box cannot
  be paused like a VM), `failed` (the box did not answer for `decisions.idle.mac_lost_s`, default 300, or the account could not
  be created).
- On release: open runs recorded (`lost` while running; no log is captured or awaited, ADR-080 addendum of 2026-12-12),
  the allocation `released`, `mac.state` `released` with `runtime_ms`, then the box's erase starts at once.
  Shielded from cancellation.
- Daemon task `mac` (every 30 s): idle, expiry, lost boxes, credit, then the erase pass.
  Reconcile step `mac` (order 46):
  closed tasks and credit.
  Observer `mac.session_end`: a session in a final state.
- Restart: allocations stay (the box keeps the work); an allocation whose session (scope `session`) or task (scope
  `task`) is no longer active on the device is released, a release that was cut off is finished (reason `failed`), a box
  left `assigned` without an allocation is erased.

## 6. Erase and verification
- States of a box: `setup` (waiting for the operator: a new box, after a restore, or a new host key to confirm) →
  `free` → `assigned` → `erasing` → `setup` (the new host key) → `free`; `failed` (the operator decides); `retired`.
- Every erase has a method, `mdm` or `restore` (`runner.mac_erase.method`; the box's own `erase_method` is the
  default).
  The daemon's erase pass (every 30 s) asks the method's eraser how far it is: `running`, `done` (then the
  verification), `setup` (a click is needed: the box goes `setup` with the reason, its screen is offered,
  `Deps.offer_screen`), `failed`.
  A failed MDM erase of a box with an ECID falls back to the restore (ADR-325 §6b).
- **MDM interface** (`agent_runner.mac.mdm`, ADR-325 §6a): `Mdm` with `devices()`, `device(serial)`,
  `clear_activation_lock(serial)`, `erase(serial)`, `command(serial, id)`, `install_package(serial, package)`.
  `MdmEraser`: start = the device is known and assigned by ADE, Activation Lock cleared, `EraseDevice` sent, the command
  ID and the time kept in `runner.mac_erase` (`mdm_command`, `mdm_sent_at`); status = the command `acknowledged`, the
  box enrolled again after the erase (`enrolled_at` later than `mdm_sent_at`), the agent package
  (`agent-mac-bootstrap`) installed once (`package_command`) → `done`; a pane the box waits on → `setup` "Setup
  Assistant waits on <pane>"; a command `error`, a box the MDM does not know or no new enrollment within 2 h →
  `failed`.
  The ADE profile the MDM must hold: `EnrollmentSettings.profile()` (`await_device_configuration`,
  `skip_setup_items`, supervised, not removable, hidden administrator `agentctl`).
- Target of [ADR-538](../adr/538-a-runner-is-only-hardware.md) §2 (rule [E-62](../KONZEPT.md#e-62), step P4): the
  connector and the operator's MDM credential it uses run in the central executor, with every verb below and the MDM
  follow-up of `MdmEraser` (also after a restore); the Mac controller asks it for the erase and the follow-up of its
  box, reads the state from it and keeps the DFU restore.
  The connector below describes the state built today.
- **Connector** (`MAC_MDM_COMMAND`, `CommandMdm`): `<connector> <verb> [args]`, the last non-empty line of stdout one
  JSON object, exit ≠ 0 `mdm_failed`, time-out 120 s, every answer checked (`mdm_answer_invalid` otherwise):

  | Verb | Answer |
  |---|---|
  | `devices` | `{"devices": [device, …]}` (at most 10000) |
  | `device SERIAL` | `{"device": device \| null}` |
  | `clear-activation-lock SERIAL` | `{"ok": true}` |
  | `erase SERIAL` / `install SERIAL PACKAGE` | `{"command_id": ID}` (`^[A-Za-z0-9._:-]{1,128}$`) |
  | `command SERIAL ID` | `{"state": "queued"\|"acknowledged"\|"error"\|"not_now"}` |

  `device` = `{serial (^[A-Z0-9]{8,14}$), enrolled, enrolled_at, last_seen (ISO-8601 with zone or null),
  ade_assigned, setup_pane (null or a pane name), packages [names]}`, exactly these keys.
  Without a connector every
  MDM erase fails `mdm_not_configured` (and falls back to the restore when the box is cabled).
- **Restore** (`agent_runner.mac.restore.DfuRestore`, ADR-325 §6b): for a box with an ECID (`agent-runner mac add
  --ecid 0x…`): `sudo -n /usr/local/sbin/macvdmtool dfu`, then `cfgutil --format JSON list` every 3 s (at most 90 s)
  until the ECID shows up, then `cfgutil --ecid <ECID> restore` in the background (at most 2 h).
  After the restore,
  with a connector the MDM follow-up of `MdmEraser` (`done` / `setup`), else `setup`: the operator finishes Setup
  Assistant with the checklist of `docs/platform/runbooks/dedicated-mac.md` and runs `agent-runner mac ready <box>
  --host-key SHA256:...`.
  A restore cut off by a runner restart starts again.
  Expected 20–40 minutes.
- **`mac.restore`** (device request, `contracts/requests/mac.restore.*`): body `{box}`; only users in
  `MAC_OPERATORS` of the device (else `failed` `forbidden`); a box that is unknown, assigned, retired or has no ECID
  is `failed` `upstream_error`; answer `{step: "done", box, state: "erasing"|"failed", problem}`.
  A running MDM erase
  is taken over by the restore.
  `agent-platform mac restore --device … --box … [--wait]`; operator:
  `agent-runner mac restore <box>`.
- **Verification** before `free` (`Macs.verify`): the host key read with `ssh-keyscan` differs from the pinned one, the
  `generation` differs from the recorded one, no account with UID ≥ 501 but `agentctl`, no `/workspace`, the helper
  answers, Screen Sharing is reachable on the loopback only (`screen_local`).
  Otherwise `failed` with the list of what
  did not hold (`problem`), and the erase is recorded `failed`; a new
  host key without the operator's confirmation leaves the box in `setup` instead (next point), with its erase still
  open until that check.
  Every erase is a row of `runner.mac_erase` (method, start, end, outcome, `confirmed_at`); an
  erase or restore of a box whose erase is still open (it waits in `setup`) continues that row under the new method,
  its commands of the old one and its `confirmed_at` dropped, as the restore of an `erasing` box and the fall-back to
  the DFU restore do: only the source of the erase that runs now confirms it.
- **Host key**: a key read with `ssh-keyscan` is pinned (`known_hosts/<box>`, `runner.mac_box.host_key`) only when it is
  the pinned key or its SHA256 fingerprint matches the one the operator read on the box itself and passed with
  `agent-runner mac ready <box> --host-key SHA256:...`.
  A new key the erase pass reads is not pinned: the box goes to
  `setup` (the `setup` problem names the command, log `runner.mac host_key_unconfirmed`), its screen is offered over
  the KVM as in §6a of ADR-325 (`Deps.offer_screen`; until the KVM is there the operator reads it locally) and nothing
  is sent to it over SSH; a key that does not match the confirmed fingerprint leaves the box `failed` ("host key does
  not match the confirmed fingerprint").
- **Confirmation by the source** (ADR-325 §7): an eraser answer with `confirmed` (`erase.Status`) sets `confirmed_at`
  of the running erase, whatever its state.
  The MDM erase confirms once `EraseDevice` is acknowledged and the box
  enrolled again after it (also while the package is pending or when it fails); the DFU restore confirms when
  `cfgutil restore` ended with exit 0 (whatever the MDM follow-up answers).
  An MDM erase that waits on a Setup Assistant
  pane is not confirmed yet: `agent-runner mac ready` of a box in `setup` asks the MDM again after the click.
  Not
  confirmed yet: the box stays `setup` with the problem "the MDM has not confirmed the erase yet: <its answer>"; a
  status that cannot be read fails the command.
  Confirmed with any other answer than `done`: the box goes back to
  `erasing` (`runner.mac erase_continued`) and the erase pass takes that answer as from any erase - the agent package
  still pending is finished and the new host key then waits in `setup` for the operator's confirmation (previous
  point); a package that failed falls back to the DFU restore or fails the box, whose confirmed erase still counts for
  a later `ready` unless a new erase starts on its row.
  `ready` verifies a box in `setup` or `failed` only when
  every allocation of the box was followed by an erase with `confirmed_at` that started at or after its release (a box
  never assigned needs none); otherwise the box keeps its state with the problem "no erase confirmed by its source
  since the last task: run agent-runner mac erase <box>" and neither the host key nor the box's answers are checked.

## 7. Data (runner migrations 0052_dedicated_mac and 0074_mac_erase_confirmed)
`runner.mac_box`, `runner.mac`, `runner.mac_mirror`, `runner.mac_erase` (see the migrations).
The booking of section 2a adds to `runner.mac` the scope `workgroup` with `booking_id`, `minimum_until`, `holder_session_id`, `holder_task_id` and `holder_seq` (runner migration `20261214091253_mac_booking`).
Runtime of a dedicated Mac
= `released_at − created_at`.

## 8. Events
- `mac.state` (scope `wg`, author the device, right `device_assigned_wg_session`, header `session` and `task` set):
  `{mac_id, state: "waiting"|"assigned"|"released", scope, purpose, box, model, chip, position, reason, until,
  started_at, ended_at, runtime_ms}`; `box`, `model`, `chip` null while waiting and after a wait that ended without a
  box.
- `workvm.run` of a command on the Mac (`workvm_id` = `mac_id`).
  Not written any more since [ADR-3022](../adr/3022-what-the-hub-stops-keeping.md).

## 9. Capacity, device overview, billing
- The heartbeat's `capacity` gains `macs_total` (boxes not retired), `macs_free`, `macs_assigned`, `macs_erasing`
  (erasing or in `setup`) when the device has a stock (`<area>/capacity.py:REPORT`).
  A box holds no RAM or VM slot of
  the controller (`USAGE` empty).
  The hub keeps them with the device's capacity; the device overview shows them.
- Billing (ADR-062, 12-billing.md §4): every assigned Mac is metered to the second as `vm_kind` `mac`, price-list size
  `mac`; a task Mac is shared by the task's holding sessions, a session Mac belongs to its session.
  Erase time is not
  billed.
- Operator: `agent-runner mac key|add|ready|erase|restore|retire|list|devices` (`agent_runner.mac.cli`).
  Target of
  [ADR-538](../adr/538-a-runner-is-only-hardware.md) (rule [E-62](../KONZEPT.md#e-62), step P4): `devices` and the
  MDM part of `erase` call the MDM through the central executor, which holds the connector and the operator's MDM
  credential; the controller's command only asks it.
  This line describes the state built today.

## 10. What production needs
- Mac minis (M6) for the stock, each cabled to its controller (a free Thunderbolt/USB-C port per box; a second USB-C
  cable from an Apple-silicon controller to the box's DFU port for the restore), on Ethernet through the controller.
- Apple Business Manager (free; D-U-N-S number of DFX) with the boxes added (bought through Apple or an authorised
  reseller, or added with Apple Configurator for iPhone) and assigned to the MDM server.
- An MDM with an API (recommendation of ADR-325 §6a: hosted, Mosyle Business first, Jamf Pro as fallback) and its
  connector for `MAC_MDM_COMMAND`; the APNs MDM push certificate (through the vendor, renewed yearly); the ADE profile
  of `EnrollmentSettings.profile()`; a Remote Management/Screen Sharing profile (macOS lets only an MDM switch Screen
  Sharing on remotely); the agent package signed with a Developer ID Installer certificate (Apple Developer Program).
- A KVM over IP per box (e.g. PiKVM on HDMI/USB), so the operator can read the new host key's fingerprint on the box
  after every erase (§6) and click Setup Assistant where the live test shows a click is still needed; without one,
  someone reads it at the box itself.
- Always: Apple Configurator (`cfgutil`, free) and `macvdmtool` on the controller for the emergency path.
- Licence: macOS on Apple hardware, one user at a time per box (exclusivity).

## 11. Tests
- `tests/platform/runner/mac/` against a migrated store with doubles for the box (`FakeControl`: host key, probe,
  account; the work VM's fake job helper) and the erase (`FakeEraser`): exclusive allocation under concurrency, waiting
  with place and reason and the time-out, extension of a held Mac, every release reason, erase → `setup` until the
  operator confirms the new host key → verification → free, a host key read from the network is never pinned without
  that confirmation (`SshControl` with doubles at the process boundary),
  a box that was not erased (same host key or generation, accounts or `/workspace` left) stays `failed`, a box is never
  handed out again before its erase is verified, restore with the operator's `ready`, `ready` of a used box only after
  an erase confirmed by its source since that use, the tool calls (exec, output,
  kill, status, sync both ways), reconcile after a restart, the billing source and the capacity counters, the CLI.
- MDM interface (`test_mdm.py`) with the MDM double (`mdm_double.py`: commands queued and acknowledged at the next
  check-in, re-enrollment after the erase, a pane that needs a click, failures per verb and command): the connector's
  closed answers, Activation Lock before the erase, the package, every failure, the state in the store, and the full
  cycle release → `EraseDevice` → re-enrollment → package → the operator's confirmation of the new host key →
  verification → the next task gets the box.
- Emergency path (`test_restore.py`, `test_requests.py`, manager tests): DFU, ECID wait, restore, time-out, the MDM
  follow-up, the fallback after a failed MDM erase, `mac.restore` only for `MAC_OPERATORS`.
- Live test (manual, on the first box): erase cycle time, whether Setup Assistant runs through without a click (Return
  to Service is unconfirmed on Mac), Xcode build, Screen Sharing through the VNC block (ADR-106).
