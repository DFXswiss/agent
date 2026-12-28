# ADR-754: The owner of an organization's shared subscription is shown, grouped by organization

Status: Accepted (2026-12-07); known limit resolved by
[ADR-788](788-one-rule-for-the-subscription-list-and-placement.md) (2026-12-08); amended by
[ADR-796](796-calm-pages.md) (2026-12-08): §3 and §9 - the ID of a shared subscription is handed out by a copy control
beside its name instead of standing on a second line; amended by
[ADR-1892](1892-subscriptions-owned-by-an-organization.md) sections 6b and 6c (2026-12-23): the web and the agent
tool title every shared subscription with its e-mail address sealed for the organization's members, no longer with
its owner's member name (summary, §3, §4, §9 and the last alternative);
the grouping by organization and the `owner_id` of the list stay; for a subscription an organization owns the
`owner_id` is that organization's ID (summary, §1, §2)

- [KONZEPT](../KONZEPT.md): [E-30](../KONZEPT.md#e-30), [E-31](../KONZEPT.md#e-31), [E-61](../KONZEPT.md#e-61)
- Deviates from DESIGN.md: no
- Summary: `shared` of `GET /v1/me/subscriptions` names the owner (`owner_id`) of a subscription released for an organization the caller and the owner are both active members of; page and tool show the owner's member name (amended by ADR-1892 §6c: the subscription's e-mail address instead) and group the shared subscriptions by organization, the operator's pool last and without owner

Amends [ADR-703](703-subscriptions-my-tasks-may-use.md) (the subscriptions my tasks may use) and, through it,
[ADR-091](091-subscriptions-at-a-glance.md) §5 and [ADR-090](090-every-subscription-logged-in-centrally.md) §3.

## Context

On 2026-12-07 one member's sessions had consumed about 29 billion tokens on three subscriptions owned by another
member of the same organization.
ADR-703 lists such a subscription to the consuming member, but by its ID only: its §2
("numbers, never the owner", the user's decision of 2026-12-03) leaves out who owns it, so the member could not tell
whose quota their sessions used.

The owner decided (2026-12-07): "If I can use it, it must be shown to me."
For organization shares the owner is shown:
"show the owner's member name for a subscription shared through an organization the viewer and the owner are both
active members of; the operator's pool stays without owner", grouped by organization on the page and in the agent tool,
building on what ADR-703 provides.
This replaces "numbers, never the owner" of 2026-12-03 for organization shares
only.

## Decision

1. **Scope unchanged.**
   Which subscriptions are listed stays the rule of ADR-703 §1 (`agent_hub.subscriptions.shared.
   usable_by`): a further record of another owner whose use mirror names an organization the caller and the owner are
   both active members of, or the operator's pool while the platform log grants it.
   No second rule is added.
   A
   subscription that stops being usable for the caller - the owner withdraws the release (measure only), the caller or
   the owner leaves the organization, the record is deleted (its metadata stays in `hub.row_history`, never the sealed
   token, rule [E-66](../KONZEPT.md#e-66)) - drops out of the next answer, and with it its owner.
   Which subscriptions sessions are placed on and how a member releases one do not change (amended by
   [ADR-788](788-one-rule-for-the-subscription-list-and-placement.md): the placement follows the same rule since).
2. **The hub names the owner by ID, never by name.**
   Each row of `shared` carries `owner_id`: the owner's user ID
   while `via.orgs` names an organization (`Shared.owner_shown`), `null` when only the operator's pool makes it usable.
   Names are sealed with the organization's key (ADR-073): the hub cannot read them.
   The caller is a member of that
   organization and reads the owner's name in its member list anyway, so the ID discloses nothing new to the caller.
   An older hub sends no `owner_id`; the clients then show the subscription as before.
   (Amended by [ADR-1892](1892-subscriptions-owned-by-an-organization.md): an organization can own a subscription.
   It is listed to its members while its use names that organization, and its `owner_id` is the organization's ID, which is no member's.
   The condition of two active members holds for a person's subscription only.
   The rule is one for the records of both providers (ADR-1882, amendment of 2026-12-27, `shared.released_in`), and one without a mirror is not listed.)
3. **The clients show the member name the organization's member list shows.**
   The page takes it from the verified
   names of the organization the subscription is grouped under (`selectDirectory`, `personName`: the member's own name,
   else the name an admin gave, else "unknown person"); the agent tool from the same verified names (`Account.names`,
   `members`).
   The row reads "Subscription of <owner>" with its ID as the small second line (`NoName`, ADR-073; since
   [ADR-796](796-calm-pages.md) behind the copy control beside the name, `NameWithId`), the
   wording the usage overview already uses for another person's subscription (`subusage.foreign`).
   The page reads the
   logs of those organizations like those of the own records' organizations (`loadSubscriptions`).
   (Amended by [ADR-1892](1892-subscriptions-owned-by-an-organization.md) §6c: page and tool title the row with the subscription's e-mail address or the reason there is none, never with the owner's member name; the tool's entry has no field `owner`.)
4. **The provider account reference is not shown.**
   The address a subscription signed in with, its own name and its
   note stay sealed under the owner's `CK` and are never opened for anybody else.
   The owner's member name answers the
   question "whose quota is this"; the provider account is personal data of the owner and their provider, and
   showing it would need the owner to seal a copy for every organization.
   A member who needs it asks the owner.
   (Amended by ADR-1892 §6c: the owner's client seals the address for each of the owner's organizations, and it names the row; the own name and the note stay the owner's.)
5. **Grouped by organization.**
   A shared subscription is listed under the first organization its use names (by ID,
   `sharedOrg` / `shared_org` - one rule in page and tool); groups are ordered by organization ID, the operator's pool
   last.
   A subscription usable through several organizations is listed once; its use names all of them.
   The page heads
   a group "Shared with the organization <name>" (`OrgName`) or "The operator's pool"; the tool gives
   `shared: [{org_id, org, subscriptions}]` with `org_id` and `org` null for the pool.
6. **Read-only.**
   Naming the owner opens nothing: the record stays the owner's (`GET` and `DELETE
   /v1/subscriptions/{id}` answer `404 not_found` to anybody else, a `PUT` of another person's record under its ID
   `409 id_conflict`, as before); the page offers no login, no link to
   "Manage subscriptions" and no use editor for a shared subscription; no command of the agent tool takes one.
7. **One count (ADR-091 §3b, §3e).**
   Shared subscriptions keep counting in "DFX Workspace" as ADR-703 §4 decided - the
   headline "net free", "usable now x of y", the next release and the course of "net free", all computed by the hub's
   summary (`GET /v1/me/subscriptions/summary`, `subscriptions summary` and `subscriptions history`) - each once,
   whatever its group.
   The grouping is the lists' only and changes no figure; the summary names no owner.
8. **One source, no new route.**
   `GET /v1/me/subscriptions` is the one answer of page and tool.
   `GET
   /v1/orgs/{org}/quotas` keeps its job (the caller's own subscription and whether the organization may use the operator's pool): it gets no
   shared subscriptions, which would make a second source of the same rows.
   Corrected 2026-12-28 (pull request #3664): this text called that the release of the operator's subscriptions; it is the permission alone and says nothing of a released subscription.
   Until 2026-12-27 it also listed the token files of the platform devices for the operator.
9. **Elsewhere still by ID.**
   The usage overview "Who used how much", the session's served subscriptions and the tool's
   `usage`, `session show` and `task usage` keep naming every further subscription of another owner by its ID
   (ADR-703 §6): they decide by the record's `primary` flag alone, without the list, also for one that is no longer
   shared.
   The ID on the second line of "My subscriptions" ties them to the owner shown there (since
   [ADR-796](796-calm-pages.md) the ID the copy control beside the name hands out, there and on "Who used how much").
   (Amended by ADR-1892 §6c: the ID says which record an entry means, and its title is the e-mail address, never the owner, on "My subscriptions" as well.
   Where the title comes from, and what it says for a record that is no longer listed, stands in [ADR-703](703-subscriptions-my-tasks-may-use.md) §6.)

## Consequences

- A member of an organization learns which member's subscription their sessions use.
  The owner learns nothing new;
  the operator's pool stays anonymous to its users.
- The fixture `invalid/shared-with-owner.json` of the list contract became valid (`valid/shared-owner.json`);
  `owner_id` must be an ID, a user's or an organization's (`invalid/shared-owner-not-uuid.json`; contract change SUB-SHARED-OWNER).
- Known limit, not changed here: the hub's list is narrower than what a device fetches for the runner
  (`store.shared_for` takes a record when the device is eligible for its owner through any organization they share,
  while the list also requires the owner's active membership in the organization the use names, ADR-703 §1).
  A
  session may therefore run on a subscription the list leaves out; aligning both is a change of the placement inputs,
  outside this decision.
  (Resolved by [ADR-788](788-one-rule-for-the-subscription-list-and-placement.md), 2026-12-08:
  list and placement follow one rule, `shared.released_in`; the device state names per shared subscription the
  organizations it is released for, and the runner uses it only for those.)

## Alternatives considered

- The hub sends the owner's name: it cannot read it (ADR-073); a plaintext copy would leak every name to the hub.
- A section per organization that lists a subscription in each of its organizations: shows the same row twice on one
  page (06-web.md §12.3b) and invites counting it twice.
- Extending `GET /v1/orgs/{org}/quotas` or a new route: a second source for the same rows (§8).
- Showing the provider account's address: refused (§4; amended by ADR-1892 §6c: it is shown).
