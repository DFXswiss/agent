# ADR-1106: A whole Mac mini is booked by a workgroup for at least 24 hours and moved between its agents at any time

Status: Accepted (2026-12-14) · Decision of the owner · Rule [E-86](../KONZEPT.md#e-86)
Amends [ADR-325](325-dedicated-mac.md) (a dedicated Mac per task or session, without a minimum period).
Reads the package form of ADR-1085 (pull request 1085: `per_package_hour`, `mac_packages`, `mac_minimum_hours`) by name where a price list has it, and needs no change when that change lands.

- [KONZEPT](../KONZEPT.md): [E-86](../KONZEPT.md#e-86), [E-08](../KONZEPT.md#e-08), [E-76](../KONZEPT.md#e-76)
- Deviates from DESIGN.md: no

## Context

The owner, 2026-12-14, verbatim:

> „das mit den 24h ist korrekt, der mac soll für mindestens 24h gebucht werden müssen, er kann dann aber innerhalb vom workspace einem agenten zugewiesen werden, und der wechsel innerhalb des workflows ist jederzeit möglich. de buchung läuft auf workspace ebene“

Apple's software licence agreement for macOS (macOS Tahoe 26, `https://www.apple.com/legal/sla/docs/macOSTahoe.pdf`, read on 2026-12-14; the same section exists since macOS Big Sur) allows leasing only under section 3, "Leasing for Permitted Developer Services".
Section 3A reads, in the part that matters here:

> "You may lease or sublease a validly licensed version of the Apple Software in its entirety to an individual or
> organization (each, a “Lessee”) provided that all of the following conditions are met:
> (i) the leased Apple Software must be used for the sole purpose of providing Permitted Developer Services and each
> Lessee must review and agree to be bound by the terms of this License;
> (ii) each lease period must be for a minimum period of twenty-four (24) consecutive hours;
> (iii) during the lease period, the End User Lessee must have sole and exclusive use and control of the Apple Software
> and the Apple-branded hardware on which it is installed, except that you, as the party leasing the Apple Software
> (“Lessor”), may provide administrative support for the Apple Software; and
> (iv) prior to using the Apple Software, the End User Lessee must review and agree to be bound by the terms applicable
> to any software preinstalled on the Apple Software, including, but not limited to Apple’s Xcode developer software and
> any other Apple or third-party software."

The same section defines Permitted Developer Services as "continuous integration services, including but not limited to software development, building software from source, automated testing during software development, and running necessary developer tools to support such activities".

ADR-325 built the dedicated Mac as a work VM: ordered by a task or a session for 15 minutes to a week, billed to the second, erased after every release.
That breaks clause (ii) for every allocation shorter than a day, and it ties the Mac to one task where the owner wants it to belong to the workspace.

## Decision

### 1. At least 24 hours

A dedicated Mac is booked for at least `LICENCE_MINIMUM_HOURS` = 24 consecutive hours (clause (ii)).
A price list that names a longer minimum (`mac_minimum_hours` of ADR-1085) makes the minimum longer; a shorter one never makes it shorter (`agent_hub.billing.mac.minimum_hours`).
Reason: the licence allows no shorter lease, and a minimum in the price list lets the owner charge more without a code change.

### 2. The booking belongs to the workgroup

"Workspace" is the workgroup.
A booking (`hub.mac_booking`) names its workgroup, its organization and the device whose stock holds the box; it is not bound to a task or a session.
Reason: on the platform, members, rights, devices and bookings of capacity are organized per workgroup, and charges go to its organization (ADR-062); a task or a session ends long before 24 hours, an organization spans several workgroups whose members must not see each other's Mac.

- The first `mac.request` of a session of a workgroup without a live booking creates the booking (`pending`); it starts (`active`) when that operation succeeded, and its minimum period runs from then.
- A member with write access books one in the web client or with `agent-platform wg mac-booking --book` for an agent of the workgroup, for 24 to 168 hours (`POST /v1/workgroups/{wg}/mac-booking`, `booked_by`); the agent's device books a box at its next desired state, and the booking starts with the first metered runtime of that Mac.
  Reason: the owner wants the workspace to book the Mac, not only an agent; an agent's `mac.request` stays the other way in.
- The booking ends at `ends_at`: the request's duration from its start, never before the minimum period ends; a later `mac.request` of the workgroup extends it to its own duration from now.
  The hub keeps the longest duration a request or member that booked or took the booking asked for (`duration_minutes`), and the start sets `ends_at` to at least the start plus that duration (`store.activate`).
- A member with write access ends it earlier, but only once the minimum period passed (`POST /v1/workgroups/{wg}/mac-booking/end`, `409 conflict` with `minimum_not_passed` before).
  A member's booking that still waits for its box is cancelled by the same call at once: it becomes `void` with `ended_by`, nothing was started or charged, and the audit row `mac_booking.end` names `cancelled`; one pending on the `mac.request` that created it answers `409 conflict` with `booking_pending` until that request ended, because its box may be on its way.
  Reason: a booking whose box never comes would otherwise block the workgroup's next booking until its end.
  "Nothing charged" holds while the device assigned no box to the booking: the device state no longer lists the booking, and the runner books none for it.
  The device may have assigned a box to the holder before the cancel reached it: that is an actual allocation, which the runner keeps until its minimum period passed, and its runtime items, which name the `void` booking, are charged at the Mac hour as a Mac of no booking.
  Assignment and preparation are two steps: the runner meters a box from its assignment (`agent_runner.mac.billing_vms`), and the holder can run commands on it only once its account is prepared (`Macs._prepare`); a box whose account could not be prepared is released at once (`prepare_failed`), and the runtime metered until then is charged the same way.
  Reason: a prepared box may already run the holder's commands, so releasing it at once would break the 24-hour minimum of an allocation (section 1, E-86), and a box the workgroup held is never free.
  The hub answers whether that is possible now (`can_end` of the read), and the web client offers the end only then, as the destructive action of its action group behind a confirmation; it computes nothing itself.
- `mac.release` never ends a booking: it only lets the agent's hold go (section 3).
- A request that failed or expired leaves the booking `void`, also one the hub's own expiry job ended: every pass of `operations.expire` voids each pending booking whose creating request ended so; nothing is charged.

Reason for "only a member ends it, only after the minimum": an agent's release must not end what the workgroup paid for, and an end before 24 hours would break clause (ii).

### 3. Assigned to one agent, moved at any time

Inside the booking the Mac is held by exactly one session of the workgroup at a time (`hub.mac_booking_holder`, one row per hold).

- **Move:** a `mac.request` of another session of the same workgroup moves the Mac to it at once, with no new booking, no new minimum period and the end only extended.
  Reason: the owner's „der wechsel innerhalb des workflows ist jederzeit möglich“; `mac.request` is the operation an agent already has, so no new operation type, no new right and no new tool are needed.
- **Assignment by a member:** a member with write access gives the Mac to another agent of the workgroup in the web client or with `wg mac-booking --assign` (`PUT /v1/workgroups/{wg}/mac-booking/holder`), with the same effect as a move.
- **A pending booking:** while a booking waits for the `mac.request` that created it, another session's `mac.request` is `rejected` with the retryable `workvm_unavailable` and a member's assignment is `409 conflict` `booking_pending`; when that request ends, the booking is `active` (the next request takes it) or `void` (the next request books anew).
  Reason: otherwise a second session could hold a booking whose creator then fails, the booking is voided and the runner keeps a box for nobody; the existing retryable code keeps the closed list of error codes unchanged.
- **Which refusal:** this refusal and the one of section 5 share the code `workvm_unavailable`, so the answer names which one it is (`mac_booking_refused`: `pending` or `elsewhere`) to a runner that announced `mac.refusal`, and the session reads a sentence of its own for each (contracts/changes/MAC-BOOKING-REFUSED.md).
  On `pending` the agent asks again shortly; on `elsewhere` it asks again later and tells the person if the refusal persists.
  Reason: the agent must act differently on the two, and the closed list of error codes stays as it is.
- **Order of assignments:** every hold has the next number (`seq`); the hub names it as `holder_seq` in the order of a `mac.request` and in the device state, and the runner carries out only a number above the one it carried out last.
  A `mac.request` order whose number is not above it gives the Mac to no session but the one that holds it now, also while nobody holds it: it fails retryable, and the agent's next request gets a new number.
  Reason: a member's assignment reaches the runner with the next desired state and an agent's request with its registration; the number keeps a late message from moving the Mac back.
- **What a move does to the Mac:** the running jobs of the previous holder are ended (TERM, then recorded; a job that does not end is `lost`), and the previous holder no longer reaches the Mac.
  The box is **not** erased: its account, its files and `/workspace` stay.
  Reason: the booking and its data belong to the workgroup, so passing the Mac on inside the workgroup is no change of customer; clause (iii) concerns the lessee, which is the workgroup's organization.
- **Release:** `mac.release` of the holder ends its hold; the booking goes on without a holder until its end, and the next `mac.request` of the workgroup takes it.
  The end of the holder's session or the close of its task lets the Mac go the same way, and so does the failure or the hub's expiry of the `mac.request` that took it: the hub ends the open hold itself with the reason `session_ended`, `task_closed` or `request_failed` (the row stays, [E-66](../KONZEPT.md#e-66)).
  Reason: a hold that holds nothing would otherwise keep showing an agent that no longer reaches the Mac.
- **Erase:** the box is erased and set up again, as ADR-325 §6 and §7 describe, only when the booking ends.

### 4. Charging

- When the booking starts, the hub books one charge of the minimum period: `minimum_hours` Mac hours, on the booking's organization and workgroup.
  A booking by an agent starts when its `mac.request` succeeded; a booking by a member with the first runtime item of its Mac (`agent_hub.macbooking.outbox`).
  The runner marks every Mac item it meters under `billing.api` 4 (`names_booking`) and names the booking in every runtime item of the booked Mac (`booking_id`, contracts/changes/MAC-BOOKING-RUNTIME.md).
  For a marked item only the item that names the booking starts a member's booking, and only the booked Mac's items are covered by the minimum period, never a Mac of a task or a session of the same workgroup on the device.
  An unmarked item, from an older runner or metered before the runner read `billing.api` 4, is matched by workgroup and device as before.
  Reason: another Mac of the workgroup on the same device must neither start a booking whose box is not ready nor run free under its minimum period.
- A Mac hour costs `mac_packages` × `per_package_hour` (12 × 0.072 = 0.864 USD in the list of ADR-1085), derived from the package price and never a second number; a list without the package price uses its `per_hour.mac` (stored history).
  The code lives in its own module (`agent_hub.billing.mac`), and the runtime handler calls it before its own pricing, so the price list parser of ADR-1085 and this change meet only in two inserted lines.
  So the minimum is 24 × 0.864 = 20.736 USD.
- The runner meters the booked Mac as before (`vm_kind` `mac`, borne by the holder, else by the session that booked it).
  The hub charges only the part of these items after the minimum period, at the Mac hour, so a booking ended after one hour costs the minimum, and one held 30 hours the minimum plus six hours.
- Charged to the booking's organization, whichever session of the workgroup holds the Mac or whether one holds it.
- Nothing is charged while billing is off: without a price list in force, or on a device that is not a platform device (the gating of every charge of ADR-062); a booking started then is never charged later.

### 5. Never another customer

During a running booking the box never goes to another workgroup or organization.

- The hub looks a booking up by the requesting session's workgroup only, and refuses to assign a holder of another workgroup (`store.OtherWorkgroup`).
- The runner keeps the box `assigned` for the whole booking, so its allocation never hands it out, and refuses a holder of another workgroup itself (`records.set_holder` matches the workgroup; `rights_denied` for such an order): the hub is not trusted with it.
- A `mac.request` of the workgroup from a session on another device than the box's controller is `rejected` with `workvm_unavailable`, and a member's assignment to such a session `409 conflict` with `other_device`, because only the controller's runner steers the box.

### 5a. The workgroup's sessions start where the Mac is

While the switch `mac_booking` is on and a workgroup has a live booking, the scheduler prefers the booking's device for every new or resumed session of the workgroup, like a device an operator chose (`agent_hub.scheduler.load.inputs`, with the switches a caller passes or those the app binds; an operator's choice still wins, and the device is a preference, never the only candidate).
Reason: the owner's rule is that any agent of the workgroup may get the Mac at any time; only a session on the controller's device can work on it, so the workgroup's sessions are placed there.
A session that already ran on another device before the booking keeps running there and takes the Mac only after it is resumed on the booking's device; the web client shows such an agent as one that cannot take the Mac now.

### 6. The hub decides, the runner carries it out

Following [E-76](../KONZEPT.md#e-76) and [ADR-820](820-a-device-decides-nothing.md), the hub decides the booking, its holder, its minimum and its end:

- the runner names the request's duration in plaintext in the registration (`mac_booking.duration_minutes`), because the hub never sees the parameters;
- the hub answers the order (`mac_booking`: `booking_id`, `ends_at`, `minimum_hours`, `holder_seq`; for a release only `booking_id`), which the runner carries out;
- the device state lists the live bookings of the device's stock (`mac_bookings`, with the holder and its number);
- the device state does not list a booking still pending on the `mac.request` that created it;
- the runner books a box for a member's booking that has none, gives the Mac to the holder a member assigned, and keeps a booked Mac until `ends_at` there, never shorter than its minimum period;
- the runner books that box only while no `mac.request` waits for a box and the booking's end has not passed;
- the `ends_at` of the device state may be earlier or later than the booked Mac's own end;
- a box that replaces a lost box of the booking starts no new minimum period: it takes over the booking's and never lasts past `ends_at`;
- a box that could not be prepared started nothing, so the next box of the booking takes over no minimum period from it;
- a `mac.request` order whose number is below the one the lost box carried out books no replacement.

A guest from before this change knows no scope `workgroup` of a Mac; the runner answers it the scope `task` in `workvm_status` (`guest_features.MAC_BOOKING`), so its answer stays readable.

The runner no longer ends a booked Mac for idleness, and for used-up credit only after the minimum period, which is paid.

### 7. Feature switch

The hub switch `mac_booking` (`src/agent_hub/features.json`, ADR-906 §11) decides where the booking is on.
It switches the booking decisions of the registration, the device-state section, the scheduler's preference and the four routes, and the web client shows the booking only while it is on.
The runner announces `mac.booking`, and the hub answers an order only to such a runner.
While the switch is off, or towards an older runner, a Mac is ordered per task or session as ADR-325 built it.
Reason: switches are hub-only and cannot switch runner code, so the runner's part is inert until the hub sends an order, and the new behaviour reaches another environment only with a one-line change of the file.

## Consequences

- A workgroup pays at least 20.736 USD for each booking, also when it used the Mac for minutes.
- One box serves one workgroup for at least a day; a stock of `n` boxes serves at most `n` workgroups at once.
- The box is erased once per booking instead of once per task, which saves erase cycles inside a workgroup.
- Data of one agent stay on the Mac for the next agent of the same workgroup; an agent that needs a clean Mac cleans `/workspace` itself.
- Only sessions on the controller's device work on the Mac; the scheduler places the workgroup's new and resumed sessions there (section 5a).
- Conditions (i) and (iv) of section 3A (developer services only; the lessee accepts the licence and the terms of the preinstalled software, Xcode included, before the first use) are not enforced by the code: they need a decision on the platform's terms of service (open point).

## Alternatives considered

- **The organization as the "workspace":** rejected, because the members of one workgroup must not reach the Mac of another workgroup of the same organization, and capacity is placed per workgroup.
- **A new operation `mac.assign`:** rejected for now, because `mac.request` already expresses "give me the Mac", and every agent and profile have it.
- **Erase between agents:** rejected, because the booking's data belong to the workgroup, and an erase costs 15 to 40 minutes and an operator's confirmation (ADR-325 §7).
- **Charging the minimum at the end:** rejected, because the lease begins at the start, and a charge then does not depend on an end the hub may learn late.

## Deviation from DESIGN.md and the concept

ADR-325 §2 (durations from 15 minutes, scope task or session) and §5 (release by idleness, session end and task close) no longer apply to a booked Mac.
The concept is extended by rule [E-86](../KONZEPT.md#e-86).
