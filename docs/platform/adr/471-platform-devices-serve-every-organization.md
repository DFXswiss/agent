# ADR-471: A certified platform device serves every organization with platform access, without an assignment

Status: Accepted (2026-12-02).
Amends ADR-075 §3 and §5 (a platform device is no longer assigned only by an admin; the
order of the devices) and ADR-079 §3 a (platform access no longer waits for an admin's assignment).
Superseded in part by [ADR-538](538-a-runner-is-only-hardware.md) (2026-12-03, rule E-62): the central executor joins like a platform device; runner devices stop receiving the keys (§4a, P7).
Amended by [ADR-1284](1284-the-least-strained-device-first.md) (2026-12-15): the hub switch `AGENT_HUB_CAPACITY_MOVE` named below is removed; the moves of ADR-631 are always on (no test run or CI check is handed, ADR-631 addendum of 2026-12-12).
Corrected by the owner's sharpening of [E-78](../KONZEPT.md#e-78) point 6 of 2026-12-22 (ADR-2020 D-2020-14): "Work, browser and test VMs of a session run on the session's device" below and the line above that no test run or CI check is handed are today's state, an open deviation, never a rule; packages ML-18 to ML-20 of [runner-host-inventory.md](../runner-host-inventory.md) end it.

- [KONZEPT](../KONZEPT.md): [E-50](../KONZEPT.md#e-50), [E-11](../KONZEPT.md#e-11), [§3](../KONZEPT.md#k-3)
- Deviates from DESIGN.md: no
- Summary: Platform devices serve every organization with platform access, without an assignment

## Context

- Rule [E-50](../KONZEPT.md#e-50): everything is available on every device of the platform without a step per
  device.
  On 2026-12-02 a second platform device came to the platform.
  It served only the organization an admin had
  assigned it to (ADR-075 §5, ADR-079 §3 a); the private organizations of the members and the organizations of the
  customers got nothing from it, and the hub could not place their sessions there while the first device was full.
- Built state: a device is a recipient of an organization's keys (04-crypto.md §6.3 W2) and a scheduling candidate
  only through a signed entry of an admin (`device_assign`, `device_assign_org`).
  Clients take the recipients from the
  verified log, never from the hub's lists, so the hub alone cannot add a device anywhere.
- Coordination: the task "E-50 Weg A" makes the personal credentials (`CK`) of every person available on every
  platform device through a shared platform key.
  This ADR changes nothing about `CK`, so there is no second
  mechanism for it (section 3).

## Decision

### 1. The device joins by itself

- **Rule (L5, all verifiers: hub, runner, web client, agent tool).**
  A `device_assign_org` whose author is the device
  itself (`by == device`) is valid when the device was never a principal of the organization, or joined it by itself
  and is no longer assigned to it (below: an admin's `device_unassign_org`) and names the certification it joined
  with (a recertified device's old keys never count again, `log_rights`, as for an admin's assignment), and the entry
  is signed
  with the signing key of the certification `platform_seq` names in the verifier's verified platform log
  (`log_signature` otherwise: without a platform state, without `platform_seq`, another device's certification or
  another key).
  At the hub the organization must have platform access (ADR-026, ADR-079: private, an explicit
  `org_platform_access`, else the switch `open_platform_access`) and the certification must still be valid
  (`log_rights`).
  The device then is a principal assigned to the whole organization, exactly as after an admin's
  `device_assign_org`, marked as having joined by itself (`Principal.self_joined`).
  Every other `device_assign_org`
  stays an admin entry.
  No new entry type, no migration (`agent_hub.log.verify.platform_join`, the runner copy,
  `web/src/core/log/verify.ts`).
- **Every verifier checks the platform access again.**
  A reader replaying the log cannot know the access at the time
  of the join, so the access is checked where it matters - when keys are wrapped and events are read: a device that
  joined by itself counts as excluded (`PlatformState.excluded`, like a decertified device: no recipient, reader or
  author) while the verifier's own verified platform log gives the organization no platform access (private, an
  explicit `org_platform_access`, else the switch `open_platform_access`).
  So a taken-over hub that slips a join into
  an organization without access gets the device no key, and an organization that loses its access later stops
  serving its self-joined devices at once: the hub marks the rotation of what they could read as owed
  (`agent_hub.platform.projection.mark_lost_access`) and the next admin client ends their assignment with R, as for a
  decertified device.
  Once the organization has platform access again, such a device joins it again by itself (no
  manual step per device, E-50).
- **The hub offers, the device signs.**
  `GET /v1/device/state` names, for an active platform device with a valid
  certification that announced `log.platform_join`, up to 50 organizations with platform access that it may join (by
  the rule above; the hub's condition `agent_hub.platformjoin.sql.self_joined` is the verifiers' `self_joined`) and
  whose active devices all announced `log.platform_join` and `log.org_assign` (`platform_join`:
  `{org_id, platform_seq, log_head}`, oldest first).
  The runner's reconcile step `platformjoin` (after the catch-up)
  signs its own entry at that head and sends it to `POST /v1/device/platform-join` (`device`).
  The hub appends it with
  the normal append (`append_batch`: L1-L8, projections, audit `log.device_assign_org`, `409 peer_outdated` while a
  device of the organization has not announced `log.platform_join`) and publishes it like every append; the `log`
  hint starts the catch-up of every holder and `log.appended` re-schedules the waiting tasks.
  A repeat of a stored
  entry answers the stored head.
- **An admin keeps the last word.**
  An admin who does not want the device removes it (`remove`, "Unpair" in the
  device list, with the rotation R as before): it stays a removed principal and never comes back by itself.
  Ending
  only its assignment (`device_unassign_org`) takes it out for now - the admin client does exactly that when the
  organization loses platform access - and a device that had joined by itself joins again while the organization has
  platform access.
  An admin's own assignment of the device (to the organization or to workgroups) ends its own join
  for good (`self_joined` false): it stays as the admin set it and never joins by itself again.
  So the device list
  offers an admin "Remove from the organization" only for a device an admin assigned; for one that joined by itself
  it offers "Unpair" alone, and the agent tool's `device unassign --org` answers `joins_again`.
  An organization without platform access (`org_platform_access` `granted: false`, or the switch off
  for a team organization without an entry) gets no platform device that joined by itself: the hub offers none and
  refuses the join, and every verifier excludes such a device (above).
  An admin's own assignment of a platform device
  stays as ADR-026 and ADR-079 §3 a describe it.
- **Existing assignments stay valid.**
  Nothing is rewritten; a device an admin assigned keeps that assignment.

### 2. Keys: the existing catch-up, nothing new

A device assigned to the whole organization is a W2 recipient of the current organization key `OK` and of every
workgroup key `WK` (04-crypto.md §6.3, unchanged).
After the join every holder adds the wraps it may create by the
catch-up of §5.11, without anybody acting:

- **the devices already in the organization** (runner step 80): the first platform device holds the keys of every
  organization it serves, so a second device gets them within one reconcile run of the first one after the `log`
  hint - seconds;
- **the members' clients** (browser, agent tool) at their next sync: for an organization that no device served yet,
  which is also the moment a member creates a task there.

Until a wrap is there the scheduler skips the device for that workgroup (`keys_pending`, ADR-075 §3), so a task never
starts on a device that cannot open it.
The wraps are HPKE to the device's X25519 key from the verified platform log;
the hub stores ciphertext only and cannot wrap.

Why this is the simplest secure way, measured against the key model (04-crypto.md, key-model.md):

- **Who authorizes.**
  Before: the platform root certifies the device, an admin's signature assigns it.
  Now: the root
  certifies the device, the organization's platform access is signed (the founder's `genesis` for a private
  organization, the root's `org_platform_access` or switch for a team organization), and the device's own key from
  that certification signs the join.
  Every input is a signature every verifier checks against its own verified logs;
  the hub's word decides nothing.
  The hub cannot add a device (it holds no device key) and cannot move a join to
  another organization or position (the entry binds `org`, `seq`, `prev`).
- **No new key, no new recipient class.**
  The device becomes an ordinary principal of the organization log, so every
  existing rule applies unchanged: W1-W3, the rotation obligation R, the exclusion of decertified devices
  (`PlatformState.excluded`), E5 for its events, the batch rules.
- **Not chosen:** a shared key for organization and workgroup keys (the platform key of "Weg A" also for `OK`/`WK`):
  it would be a second path to the same keys beside the catch-up that every organization device already uses, and it
  would need a new recipient kind in every wrap rule.
  A recipient class "every certified platform device" without a
  log entry (like the support roster of ADR-096): every event check, every device route and every projection would
  need a second source of members.
  An admin's client that assigns every new platform device automatically
  (`ensureDevice` extended): it needs an admin online, so an organization whose admins are away would never get the
  device, which contradicts E-50.

### 3. Personal credentials (`CK`): unchanged here

The W2 rule for the `cred` scope is not changed: a device assigned to a workgroup of an organization in which the
owner consented is eligible for the owner's `CK`, so a joined device is eligible like an assigned one, and holders
wrap `CK` for it by the existing catch-up.
Making `CK` available on every platform device, also for members admitted
without consent (ADR-060), is the platform key of the task "E-50 Weg A"; it covers every platform device at once and
needs nothing from this ADR.
Once it is built, the per-device wraps of `CK` for platform devices are no longer needed
for availability; whether they stay is that task's decision.

### 4. Placement: the device with the most free room

> **Superseded by [ADR-819](819-one-load-score-per-device.md) (2026-12-08, rule E-71).**
> The order of the devices of this section, with both of its
> amendments, and the addendum of 2026-12-07 at the end of this document (a device whose work starts wait) no
> longer apply.
> A new session goes to the eligible device with the smallest occupancy once it takes the work, then the lowest stored load score, then the devices in turn ([ADR-1452](1452-all-work-symmetric-across-eligible-runners.md), 2026-12-16); the free room, the level, a waiting work VM queue and an inbox that is catching up order
> nothing.
> What stays of this decision: a platform device joins by itself and is a candidate without an
> assignment (§1-§3, §5-§7).
> The text below is the record of the former rule.

The order of the candidates (ADR-075 §3, `agent_hub.scheduler.core.ranked`) keeps its first keys - a device that
would take the session only as a last resort (level 4) after all others, a device whose work starts wait after one
whose do not (`work_waits`, addendum of 2026-12-07), and a device whose inbox is still working through the
workgroup's events (`catching_up`) after one that is not - and then puts the free room of the device first: a device without the capacity
warning (`capacity_low`) before one with it, then the free RAM of the real host beyond
its reserve less what the work VMs waiting in its queue will take (`Capacity.host_free_mib`: `memory_free_mib` less
`memory_queued_mib`, ADR-364, CAPACITY-STATE) measured from the usable device with the most of it (also one that would
only take the session as a last resort, level 4, which still ranks after all others), in whole session VMs (8 GiB; a
runner of an older release that does not report it counts as having none free, so among such runners the order stays
the one of ADR-075 §3), then the existing order (level, free slots, free VM memory, device ID).
Every device within
one VM of that best one ranks like it, so there the level decides: a workgroup's running VM is used before a new VM is
started elsewhere for a difference that would not hold one more VM.
The steps count from the best device, not from
zero, so no fixed boundary splits the devices; two devices less than one VM apart further down can still fall into
neighbouring steps, never more than one apart.
(Since the addendum of 2026-12-07 the running VM is used first only
among devices whose work starts do not wait: a device whose work starts wait goes after the others even with the
workgroup's running VM.)
A platform device that joined an organization by itself is no candidate there while the organization has no
platform access (section 1).
Work, browser and test VMs of a session run on the session's device
(13-work-vm.md), so they follow the same choice.
The waiting reasons, refusals (level 4) and the device a person
chose are unchanged.
(Addendum 2026-12-05, ADR-631, behind the hub's `AGENT_HUB_CAPACITY_MOVE`: a test run or a CI
check of a device short of room may run on a device with room; ADR-631 §8, 13-work-vm.md §12.2a, 16-ci-runners.md
§18.1.)

*Amended by [ADR-626](626-placement-follows-cpu-load.md): the capacity warning is split into its two halves, and the
CPU comes before the RAM - after the last resort, a device whose work starts wait (addendum of 2026-12-07) and the
catch-up, which stay the first three keys, a device whose CPU
load with its starts in flight is over its bound after every device that is not, then a device short of memory, then the CPU headroom in steps of 20 points measured from the best device, then the
free RAM in whole session VMs as above.
Each step is measured from the best device among those that tie on every key
before it (last resort, work starts wait, catching up, CPU over, memory short, and for the RAM step also the CPU step), not among all
candidates.*

*Addendum 2026-12-07 ([ADR-626](626-placement-follows-cpu-load.md), its addendum): a device over its capacity gets no
new main session while another usable device is not (and is neither the last resort nor catching up, and its work
starts do not wait), also not into a running VM of the workgroup - the hub's order already ranks it so, and its runner
refuses a new main session while its host is over its CPU bound or short of really free memory (05-runner.md §3.3), so the hub places the attempt elsewhere.
With every device over its capacity
the attempt the hub sends back to a device that refused the task's previous attempt there is admitted (the last
resort).*

### 5. Visible

`GET /v1/orgs/{org}/devices` adds to every platform device `serves {orgs, joined_by_itself, sessions, vms}`: in how
many organizations it has an active assignment, whether it joined this organization by itself, and its occupying
sessions and live VMs over every organization - counts only, nothing about other organizations.
The device list of
the web client shows the organizations ("Organizations served: N", and "Joined by itself, without an assignment by an
admin"); how much runs on the device it already names in the details "Running VMs" and "Active sessions", so it does
not repeat them (06-web §12.3b).
A device of an older release that stays a member of an organization (also a decertified
one an admin has not removed yet) keeps that organization from being offered for joins (`peer_outdated`) until it is
updated or removed.

### 6. Rollout and the way back

1. Hub and web client of this release first: until a runner announces `log.platform_join` nothing changes.
2. Runner update on the platform devices: each announces the feature and, within one reconcile run (30 s, 50
   organizations per run), joins every organization with platform access it never was a principal of; the devices
   already there wrap the keys for it.
   Organizations with an organization device of an older release are offered only
   once that device is updated (`peer_outdated` otherwise).
3. Agent tools: an older agent tool refuses a log with such an entry (`log_signature`) until it is updated, as with
   ADR-075; the update is a rollout step for its users.
   The web client comes with the hub.
4. Way back: the entries stay in the logs.
   A runner, web client or agent tool older than this release cannot read
   those logs any more, so the platform devices are not downgraded below it.
   An admin removes a device from an
   organization as before; a decertification makes the hub mark every organization of the device
   `rotation_pending`, and the next admin client sends `device_unassign_org` + R as for every platform device.

### 7. What changes for trust (threat model, 04-crypto.md §9)

- A platform device now holds the keys of every organization with platform access, not only of those whose admin
  assigned it.
  That is the purpose of E-50: platform devices are run by the operator, and an organization with
  platform access already trusts "a platform device" with the plaintext of what runs there (A7).
  The residual risk of
  a compromised runner device grows from "the organizations that assigned it" to "every organization with platform
  access"; the mitigation stays decertification plus rotation, and an admin may remove a platform device from the
  organization for good.
- The operator's certification now suffices to put a device into every such organization.
  Before, an admin's
  signature was needed as well.
  A false certification (the root key) was already a total compromise of the platform
  devices; the residual risk is unchanged in kind and stated here.
- A taken-over hub can withhold `platform_join` (the device then serves fewer organizations) or name a wrong head
  (the entry is refused).
  It can make an honest certified device sign a join for an organization without platform
  access and store it (the device cannot tell a private organization from a team organization before it read the
  log), but that gains nothing: every verifier excludes the device there by its own verified platform log, so nobody
  wraps a key for it and none of its events is accepted; the admin's client removes it with the next rotation batch.
  It cannot forge a join of a device (no device key) or move one to another organization or position (the entry binds
  `org`, `seq` and `prev`).
- The route answers `forbidden` alike for an unknown organization, one without platform access and one the device
  already was a principal of, so a device learns nothing about organizations it may not join.
  `serves` of the device
  list carries counts only; the sessions and VMs it names are the device's totals that `capacity` already reports.

## Consequences

- A new platform device serves every organization with platform access a few seconds after its runner is updated,
  without an admin; the scheduler uses it as soon as it has the keys of a workgroup.
- An admin's removal of a platform device holds for good; an organization that wants no platform device at all asks
  the operator for `org_platform_access` `granted: false` (team organizations).
- Logs with a join cannot be read by runners, web clients and agent tools of an older release (feature gate for
  devices, rollout step for agent tools).

## Deviation from DESIGN.md

None beyond ADR-001.

## Addendum (2026-12-07): a device whose work starts wait goes after the others

> **Superseded by [ADR-819](819-one-load-score-per-device.md) (2026-12-08, rule E-71).**
> A device whose work starts wait is no longer passed over:
> its load score is the only signal.
> The text below is the record of the former rule.

Observed on 2026-12-07: a newly added platform device got new tasks while four work VM requests of one of them in a
row waited 15 minutes each at place 1 or 2 of its queue and ended with "No capacity for a work VM became free in
time"; two other platform devices had room for work VMs at the same time.
The order of section 4 judges the room of a
device for a session (since ADR-626 its CPU with the starts in flight, its memory warning and its free RAM), not whether it can start the work VMs that run beside the
session, and the admission of a work VM is stricter than that of a session for the CPU (05-runner.md §3.8).

Decision: a device whose newest VM start queue (VM-QUEUE, 08-monitoring.md §4.2, `hub.device_vm_queue`; fresh, below)
holds a work start that had waited longer than `WORK_WAIT_SECONDS` (60 s, the runner's `SLOW_QUEUE_SECONDS`) when the
device sampled it counts with `work_waits` and goes after every other device with room, before a level-4 device: it
is the second key, after the last resort and before the catch-up and the CPU and memory keys of ADR-626 (03-api.md
§4.6.2).
It only reorders: when every device with room waits, the order of section 4 decides and no
session waits for it.
It uses only what the hub already stores (no new field, no migration), the same for every hub
process and after a restart.
The hub does not know whether a session will need a work VM, so every session is
ordered this way, also away from a device that holds the workgroup's running VM.
A chosen device and the rules of an
organization's own devices are unchanged.
It applies to every placement through the scheduler: a new task, a follow-up
after a stop, the next attempt after a refusal and the move of a failed device (ADR-087).
A session already on such a
device stays there: ADR-631 moves a task off a device that is short of room and is the complete answer; this order
holds until it is live.

Its limits; each fails open, so the device is then not passed over:

- The age of a start takes both times from the device (the sample's `ts`, the entry's `since`), so no clock
  difference decides the age.
  Whether the queue is fresh, however, compares the device's `ts` with the hub's clock:
  the placement counts a queue only while its `ts` lies within the monitoring's stale bound (`STALE_SECONDS`, 60 s)
  behind or ahead of the hub's clock, judged by the database on the stored `ts`, so no stored time can make a
  placement fail.
  A device clock more than 60 s behind or ahead, or samples that arrive more than 60 s late, switch
  the rule off for that device.
  The store replaces a queue only with a newer `ts`, so a sample with a `ts` far in the
  future (the outbox accepts any `ts` up to the year 9999) keeps the rule off for that device until the hub's clock
  reaches it or the row is deleted; it never passes the device over.
- After a time-out the runner keeps the request's place without an admission ticket (`Place.kept_until`), so between
  two requests of the same task the queue reports no work entry, and a placement in that gap goes to the device.
- The outbox checks only the pattern of a stored `since`; an entry whose `since` names no real day (02-31) or whose
  shape cannot be read proves no wait, and the other entries are still judged.
