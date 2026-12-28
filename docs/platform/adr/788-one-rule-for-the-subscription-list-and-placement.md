# ADR-788: One rule for the subscription list and the placement

Status: Accepted (2026-12-08); amended by [ADR-818](818-the-hub-chooses-the-subscription-of-a-session.md)
(2026-12-08, rule E-73): §1, §3, §4 and §5 - the hub places a session on a released subscription and orders the move
when a release ends; the runner's own check of the sealed use and "never keeps the token" stay
Amended by [ADR-1907](1907-an-admins-private-organization-uses-the-organizations-accesses.md) (2026-12-21): §1 and §3 -
a session of an admin's private organization is also served for the organizations its owner is an active admin of.
Amended by [ADR-1882](1882-review-2-prefers-the-accepted-second-program-model.md) (2026-12-27, section "Amendment of 2026-12-27: both programs alike for a person"): the one rule reads the subscriptions of both programs in one statement; every caller names the kinds it asks for.

- [KONZEPT](../KONZEPT.md): [E-30](../KONZEPT.md#e-30), [E-31](../KONZEPT.md#e-31)
- Deviates from DESIGN.md: no
- Summary: which further subscriptions a session may run on and which the page "Subscriptions" and the agent tool list follow one rule of the hub (`agent_hub.subscriptions.shared.released_in`); the device state names, per shared subscription, the organizations it is released for, and the runner uses it only for those;
  a session whose subscription stops being released moves to another entry, is paused or fails, and never keeps the token

Amends [ADR-754](754-the-owner-of-an-organizations-shared-subscription.md) (its known limit),
[ADR-703](703-subscriptions-my-tasks-may-use.md) §1, [ADR-090](090-every-subscription-logged-in-centrally.md) §3,
[ADR-081](081-model-access-fallback-and-dfx-access-on-own-hardware.md) §8 (duplicates),
[ADR-641](641-choose-the-model-of-every-task.md) §4 (the model picker's pool) and
[ADR-086](086-volume-resilience.md) §2 (the list of shared subscriptions is no longer bounded).

## Context

ADR-754 recorded a known limit: the hub's list of shared subscriptions (`GET /v1/me/subscriptions` `shared`,
`shared.usable_by`) was narrower than what a device fetched for the runner (`store.shared_for`).
A session could run on
a subscription the page and the tool did not show - for example the subscription of a member who had left the
organization while its sealed use still named it.

The owner decided (2026-12-08): "If I can use it, it must be shown to me."
A session must never be placed on a
subscription that the list does not show to the people whose sessions use it.
The direction is the owner's release:
nothing is widened; where the placement took a subscription the list left out, the placement stops taking it.

## Decision

1. **One rule, implemented once.**
   `agent_hub.subscriptions.shared.released_in(connection, orgs, platform)` answers,
   for a set of organizations, every further `claude_subscription` record whose use mirror names one of them that its
   owner is an active member of, or puts it into the operator's pool while its owner holds the platform role `operator`
   and the verified platform log grants one of them the operator's subscriptions - and per record exactly those
   organizations.
   (Amended by [ADR-1892](1892-subscriptions-owned-by-an-organization.md): a record an organization owns counts for that organization when its use mirror names it; the owner's membership is asked of a person only.)
   Every consumer asks it and adds no condition of its own to what a session may use:
   - the list (`usable_by`) with the caller's organizations, leaving out the caller's own records (they are listed as
     own records);
   - the device state (`store.shared_for`, `GET /v1/device/state` `subscriptions.shared`) with the organizations the
     device is assigned in; each row now carries `orgs`, the organizations it is released for (`api` 5);
   - the model picker (`GET /v1/orgs/{org}/models`, `choice.shared_with`) with the task's organization;
   - the duplicate check (`accounts`) through the same membership condition (`shared.OWNER_IN_ORG`).
     So for a session of organization O the subscriptions the hub releases are exactly those the list shows every
     member of O through O (or through the pool while O is granted) - all of them: the list is not cut (§2 l).
     (Amended by [ADR-1907](1907-an-admins-private-organization-uses-the-organizations-accesses.md), 2026-12-21: while the
     switch `admin_private_accesses` is on, a session of a private organization whose only active user member is an
     active admin of other organizations is served for those as well - `shared.admin_orgs`, read from the membership
     at every decision; the list needs no change, since that member's list shows their releases already.)
     The runner (`operator.Pool.allowed`) uses a shared
     subscription for a session of O only when its row names O **and** its sealed use allows O. (Amended by
     [ADR-818](818-the-hub-chooses-the-subscription-of-a-session.md) §3 to §5, 2026-12-08: the hub asks the rule once
     more, for the placement itself - it chooses the released subscription a session runs on and names it in the
     session's access order; the runner makes this check for the ordered records and, while a gateway may hold their
     token, for the records its live sessions are bound to or hold as their installed holder - for no other listed
     record.)
2. **Every difference found, and its decision.**

   - #: a
     - Difference between the list and the placement before: Owner membership: the list required the owner's active membership in the organization the use names; the device feed took the record when the device was eligible for the owner's `CK` through **any** organization they share, and the runner checked only the sealed use.
       A member who left O kept serving O's sessions.
     - Decision: The placement follows the list: a release counts only for an organization the owner is an active member of.
       Neither listed nor placed.
   - #: b
     - Difference between the list and the placement before: Granularity: the device feed was per record, the runner per session organization.
       A record released for Y (owner a member of Y only) reached a device serving O and Y and served O's sessions when its sealed use named O.
     - Decision: Rows carry `orgs`; the runner uses a row only for those organizations.
       Neither listed nor placed for O.
   - #: c
     - Difference between the list and the placement before: The operator's pool, owner role and grant: the device feed sent every record with the pool flag to every platform device, without the role or the grant; the runner checked the role and the grant by the verified platform log **or** the device's environment list (`AGENT_RUNNER_OPERATOR_SUBSCRIPTION_ORGS`, ADR-052);
       the list counts the pool only for an organization the log grants and an owner with the role.
     - Decision: The hub applies role and grant (log only, the hub knows no device's environment list); an organization granted only by a device's environment list no longer gets the shared subscriptions of the pool.
       Granting it in the platform log (ADR-079) gives it the pool, listed and placed.
       Until 2026-12-27 such an organization kept the device's token files; since then the environment list grants nothing (ADR-538 section 5a).
   - #: d
     - Difference between the list and the placement before: Record kind: the device feed did not check `kind = claude_subscription`; the list did.
     - Decision: Both use the rule, which checks it.
   - #: e
     - Difference between the list and the placement before: Model picker: `choice.shared_with` used the mirror alone (no owner membership, no role check of the pool's owner), so a model could show as available through a subscription the list does not show.
     - Decision: The picker asks the rule.
   - #: f
     - Difference between the list and the placement before: Duplicates (ADR-081 §8): a further record whose mirror named an organization of the user made the user's own subscription a duplicate without the owner's membership, so after (a) the own subscription would be skipped for a subscription no session may use any more.
     - Decision: The duplicate check takes the owner's membership as well.
   - #: g
     - Difference between the list and the placement before: Pool on a device of an organization: the device feed sends the pool only to platform devices; the list shows a pool subscription wherever the caller's sessions run.
      - Decision: Kept: it decides **where** the subscription runs, not whether - the operator's pool is served by platform devices.
       Nothing is placed that the list does not show.
   - #: h
     - Difference between the list and the placement before: Key eligibility: the device feed needs the device to be eligible for the owner's `CK`; the list does not look at devices.
     - Decision: Kept: it decides which device can carry the subscription.
       A listed subscription no device of an organization can open is not used there, like one without room.
       A device that loses the owner's eligibility (the owner's workgroup access or the device's assignment ends) no longer gets the row, so for that device the release has ended (§4): a session there moves to another entry or is paused or fails, and may continue on another device that holds the key - the device may not keep a key it may no longer hold.
   - #: i
     - Difference between the list and the placement before: The caller's own records: the list leaves them out of `shared`; the placement uses them for the owner's own sessions.
     - Decision: Kept: they are listed as the caller's own records.
   - #: j
     - Difference between the list and the placement before: Sealed use and mirror: the runner checks the sealed use, the hub only the mirror (the owner's client writes both).
     - Decision: Kept (§3): the runner's check stays on top; a sealed use wider than the mirror is now bounded by the rows' `orgs`, a narrower one lists a subscription the runner refuses (ADR-703 §1).
   - #: k
     - Difference between the list and the placement before: Usage attribution (`subscriptions.outbox`): a `usage` item is kept on a further record whose mirror names the session's organization or the pool.
     - Decision: Kept: it records what already ran - a turn that ended while a release ended must still be counted (E-66); it places nothing.
   - #: l
     - Difference between the list and the placement before: The list's bound: the list named at most 100 subscriptions of other owners, the newest changes first (`MAX_SHARED`, ADR-086 §2), and said `shared_truncated` when it cut more; the release has no bound.
     - Decision: The owner's decision (2026-12-08): "A documented exception (A) would break that rule, so it is not acceptable as the end state" - the list is no longer cut.
       `shared` names every subscription the caller's sessions may use, `MAX_SHARED` and `shared_truncated` are gone (contract change SUB-SHARED-ALL), the page shows every one in a windowed list (`WindowedList`, list `subscriptions.all`, until 2026-12-26 one list per group, ADR-086 §1) and the agent tool lists all of them;
       the contracts bound one answer to what fits the signed clients' 8 MiB, and the hub logs a caller above it instead of cutting (Consequences).
       These are subscriptions the owners validly release (the rule of §1), so showing them is what the rule asks.
       Cutting the placement instead could not follow the list: its cut was per person over all of their organizations, the placement's per organization of a session.

3. **The runner's own check of the sealed use stays** (ADR-090 §3: the runner trusts only the sealed body).
   It changes
   in one point: it is applied in addition to the hub's `orgs` (`Pool.lists` and `Pool.seals`), so the hub can only
   narrow a release, never widen it.
   A row without valid `orgs` (a hub before this change) releases nothing.
   (Amended by [ADR-1907](1907-an-admins-private-organization-uses-the-organizations-accesses.md), 2026-12-21: while the
   device state names `subscriptions.admin_private` true, the runner and the central relay take, for a session of an
   admin's private organization, the organizations its owner is an active admin of in their own verified logs
   (`agent_runner.model.hosted.admin_orgs`) besides the session's own; the row and the sealed use must still name such
   an organization.)
   (Amended by [ADR-818](818-the-hub-chooses-the-subscription-of-a-session.md) §5 and §9, 2026-12-08: the check is
   made for the ordered records and, while a gateway holds their token, for the records its live sessions are bound
   to - for no other listed record -, and a failed check of an order is reported to the hub, which decides again; the
   runner takes no other record in its place.)
4. **A running session whose subscription stops being released** (the owner leaves the organization, withdraws the
   release, the organization loses the pool's grant, the record is deleted, or the sealed use no longer names the
   organization - and, for one device, when that device loses the owner's key eligibility and so its row, §2 h):
   consistent with a withdrawn or exhausted subscription (ADR-090 §3, ADR-081 §4) and without a silent fallback.
   (Amended by [ADR-818](818-the-hub-chooses-the-subscription-of-a-session.md) §6, 2026-12-08: the hub sees the end
   of the release, decides the move, the pause or the failure below and sends a new access order; the runner executes
   it at once and never keeps the token.)
   - The renewal of its gateway (every few seconds, `model.gateways.operator_target`) moves it in place to another
     usable entry of the pool that serves its organization and model (as for a withdrawn use or a used-up file).
   - When none can take it, the access is **withdrawn at once** (`ENDED`): the gateway gets a provisioning without
     secret, so the running turn ends at its next request - it never keeps the token of a subscription the list no
     longer shows (before, the gateway kept what it held while the pool had no other usable entry).
     A running main
     session then gets a `switch` pause when another access kind is allowed now, or a `wait` pause while the accesses
     it may use are used up, as on an exhausted pool; `model.fallback` suspends it - also when the access is free again
     before its run, since the gateway holds no credential any more - and continues it with the sentence of its pause
     when an access is free (the resume resolves the access anew).
     A subagent, a session still starting and a session without any access fail with
     `model_access_unavailable`, as for a withdrawn own access.
   - Only a known end counts: a pool that has not read a list yet, an entry still released that cannot be opened
     right now (a failed fetch, an expired token) and an entry the list names in a row without valid `orgs` (a hub
     before this change, `Pool.unknown`: still read, so a session already on it stays by its sealed use, `Pool.former`)
     keep the existing rules (`Pool.ended`), as does an entry a list with a row the runner cannot read does not name
     (`Pool.unsettled`: such a list is no complete projection, so the entry is neither ended nor revoked).
5. **Roll-out.**
   Hub first (ADR-090 consequences): it sends `orgs` and `api` 5.
   A runner before this change ignores
   `orgs`; it already gets only records the rule releases for one of its organizations, so with the hub's update case
   (a) ends where the device serves no other organization the use names, and case (c) on a platform device that serves
   no granted organization.
   On a device that serves such a second organization - and for case (b) - they end only with
   the runner's update, which therefore follows the hub's at once.
   A runner of this change towards an older hub places
   no new session on a shared subscription (rows without `orgs`) until the hub is updated - never more than released
   -, and a session already running on one keeps the former rules (no known end, §4).
   (Amended by
   [ADR-818](818-the-hub-chooses-the-subscription-of-a-session.md) §7, 2026-12-08: the same principle for the access
   order - an older runner keeps choosing among the rows bounded by `orgs`; a runner without choice logic towards a
   hub that sends no order starts no session on a model access and says so.)

## Consequences

- The known limit of ADR-754 is resolved: a subscription whose owner is no longer an active member of the organization
  its use names is neither listed nor placed; a still released one is both.
- Sessions of an organization that only a device's environment list named have no pool until the organization is granted in the platform log (case c; since 2026-12-27 the list has no effect at all).
- The device state grows by the organization IDs per shared row; the hub already knew them (ADR-090 consequences).
- Contract changes SUB-RELEASE-ORGS (`contracts/changes/SUB-RELEASE-ORGS.md`) and SUB-SHARED-ALL
  (`contracts/changes/SUB-SHARED-ALL.md`).
- `GET /v1/me/subscriptions` and the summary grow with the number of shared subscriptions (a few dozen today).
  No
  count bounds that set: like the membership of an organization (ADR-086 §2) it is complete by design and grows only
  with releases, each an explicit act of an owner who is an active member - each owner holds at most 200 records, but
  the number of owners is not bounded.
  Its contracts' bound is what one answer can carry: 5000 subscriptions of other
  owners (`shared.SHARED_ANSWER`; measured about 0.6 KB a row of the list and 1.1 KB an item of the summary, which also
  holds 200 own records and until 2026-12-27 held up to 1000 token files, so both stay below the 8 MiB the signed clients accept).
  The hub logs a
  caller above it (`subscriptions_shared_over_answer`) and still never cuts; before a caller comes near it, the list
  and the summary must be paged.
  The page renders at most 200 rows of a group at once (`WindowedList`); the volume
  gate measures it with 400 (`scripts/hub_test_volume.py`).

## Alternatives considered

- Showing more on the list instead (for example a subscription of a member who left): the owner's release cannot be
  valid for an organization the owner no longer belongs to - the owner's client wrote the mirror while a member, and
  nobody of that organization may act on the owner's decision any more.
  Refused.
- Letting the runner check the owner's membership itself: the runner has the verified logs of its organizations only,
  and a second implementation could drift from the hub's; the hub names the organizations instead.
- Letting a session finish its turn on a subscription whose release ended: it would keep running on a subscription the
  list no longer shows, for as long as the turn lasts.
  Refused.
