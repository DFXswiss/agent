# ADR-703: "My subscriptions" shows every subscription my tasks may use

Status: Accepted (2026-12-03); amended by [ADR-754](754-the-owner-of-an-organizations-shared-subscription.md)
(2026-12-07): the summary, §1, §2, §4, §5, the consequences and the alternatives for organization shares - one shared with an organization names its owner and the
shared subscriptions are grouped by organization; the operator's pool stays without owner; amended by
[ADR-788](788-one-rule-for-the-subscription-list-and-placement.md) (2026-12-08): §1 - the scope rule is also the rule
of the placement; amended by [ADR-818](818-the-hub-chooses-the-subscription-of-a-session.md) (2026-12-08, rule E-73):
§1 - the hub, not the runner, chooses among the subscriptions of the scope and applies the order of the model access
setting; amended by
[ADR-796](796-calm-pages.md) (2026-12-08): §2 - on "My subscriptions" the ID of a shared subscription is no second
line any more but handed out by a copy control beside its name; amended by
[ADR-1892](1892-subscriptions-owned-by-an-organization.md) section 6c: the summary, §2, §4, §5, §6 and the
consequences - a shared subscription is named by its e-mail address, never by its owner's member name; amended by
[ADR-896](896-workspace-members-see-the-use-of-the-workspace.md) (2026-12-10): §2 - "nothing of other people" no
longer holds for the use: every member of a workspace sees the whole use of its subscriptions on "Who used how much"
and in the bar chart "Token use per hour"; amended again by ADR-896 §8 (2026-12-12): with the feature
`workspace_usage` the chart counts every session of the active workspace on any access, not only the subscriptions the
page lists

- [KONZEPT](../KONZEPT.md): [E-30](../KONZEPT.md#e-30), [E-31](../KONZEPT.md#e-31), [E-04](../KONZEPT.md#e-04)
- Deviates from DESIGN.md: no
- Summary: `GET /v1/me/subscriptions` also gives, as `shared`, every subscription of another owner the caller's sessions may use (the operator's pool, an organization's share) - named by its ID only, with its reading, the hub's states, the caller's own use and tasks, never its owner;
  the page "My subscriptions" counts them in "DFX Workspace" and lists them apart, `agent-platform subscriptions list` shows them under `shared`; the hub's summary counts them in every figure (ADR-091 §3e) (amended by ADR-754: one shared with an organization names its owner, and both group them by organization)

Extends [ADR-091](091-subscriptions-at-a-glance.md) (the page and its one count) and
[ADR-103](103-subscription-usage-per-person.md) (the use per person) on the use of
[ADR-090](090-every-subscription-logged-in-centrally.md) §3.

## Context

A user saw on "My subscriptions" and in `agent-platform subscriptions list` only the subscriptions they own.
Their
sessions mostly run on subscriptions owned by somebody else: the operator's pool and the shares of their
organizations.
On 2026-12-03 a user saw "1 subscription, usable now: 1 of 1, net 20% free" for their own subscription,
while `subscriptions usage` showed their sessions on about twenty subscriptions of the operator.
Where their quota
comes from and how much of it is left was not visible.
ADR-091 §5 ("Only the owner") and ADR-103 §3 (another person's
subscription only when the caller used it in the span) were the reasons.

The user decided (2026-12-03):

1. Both the web page and the agent tool (`subscriptions list`, and `usage` where it fits) show them.
2. Per subscription of another owner: a label or stable short ID (no owner address, never a token), what is left of the
   5 hours and the week with their resets, which of the user's tasks and sessions use it, and the user's estimated
   share.
3. Scope: every subscription the user's sessions **may** use (the operator's pool and the organizations' shares), not
   only those used in the current window; the headline "net free" and "usable now x of y" count them too; the own
   subscriptions stay visibly apart.

## Decision

1. **Scope: the rule of the use, on the hub's mirror** (`agent_hub.subscriptions.shared.usable_by`).
   A further
   `claude_subscription` record of another owner is listed when its use mirror (`hub.subscription_use`) names an
   organization the caller is an active member of and the owner is an active member of as well (amended 2026-12-07
   after the second review of #703: the owner's client writes the mirror, so without this an outsider could name any
   organization and fill its members' lists; amended again 2026-12-07 after the second review of #730: this is
   narrower than what a device fetches and the runner allows - `store.shared_for` takes a record when the device is
   eligible for its owner through any organization they share, and `Pool.allowed` checks only the sealed use - so on a
   device that serves several organizations a session may use a record this list leaves out; that gap ended with
   ADR-788 on 2026-12-08, see below), or puts it into the
   operator's pool while the verified platform log
   grants the operator's subscriptions to one of those organizations and the owner holds the platform role `operator`
   there - the rule the runner applies to the sealed use (ADR-090 §3).
   (Amended by [ADR-1892](1892-subscriptions-owned-by-an-organization.md): a record an organization of the caller owns is listed when its use mirror names that organization; the owner is then no member but the organization itself.
   This holds for a `claude_subscription` and an `openai_subscription` alike: the rule is one for the records of both providers (ADR-1882, amendment of 2026-12-27, `shared.released_in`), and one without a mirror is not listed.
   The mirror of an `openai_subscription` is written by the database when the record becomes the organization's (triggers `credential_org_use_insert` and `credential_org_use_move`), that of a `claude_subscription` from the use a client or the login seals into it.)
   The hub knows only the mirror.
   (Amended by
   [ADR-788](788-one-rule-for-the-subscription-list-and-placement.md), 2026-12-08: this rule is
   `shared.released_in`, the one rule of the list and of the placement; the device state, `store.shared_for`, asks it
   with the device's organizations and names per record the organizations it is released for, keeping only the
   device's key eligibility as its own condition - where a subscription runs, not whether.)
   The runner's check
   (`Pool.allowed` of `agent_runner.model.operator`) has another job: on one device it decides whether one session may
   bind one opened record, by the sealed use - on top of the organizations the hub names for it -, which the hub does
   not have; so the hub cannot call it.
   A mirror that claims more than the sealed use lists a subscription the runner
   then refuses.
   Nothing is listed that no session of
   the caller could use: no primary record of another person, no record "measure only", no use of another
   organization.
   The user's model access setting (`own` first, fallbacks) is not part of the scope: it decides the
   order, not what may be used.
   (Amended by [ADR-818](818-the-hub-chooses-the-subscription-of-a-session.md) §2 to §5,
   2026-12-08: the hub applies that order and chooses among the subscriptions of the scope by the rule of
   [KONZEPT E-73](../KONZEPT.md#e-73); the runner's check stays what the sentences above say - whether one session may use one opened
   record, by the sealed use - and no longer includes a choice.)
   The answer lists them, the newest changes first (amended by
   [ADR-788](788-one-rule-for-the-subscription-list-and-placement.md) §2 l, 2026-12-08: every one, no longer at most
   100 with `shared_truncated` - what a session may be placed on is shown), and so do `subscriptions list` and the
   counts.
   The page shows them grouped (amended by ADR-754: one list per organization they are usable through, the
   operator's pool last, each group a windowed list, ADR-086 §1; since 2026-12-26 as rows of the one windowed list `subscriptions.all`, each naming its organization or the pool, [ADR-796](796-calm-pages.md) §13).
2. **What is shown: numbers, never the owner** (amended by
   [ADR-754](754-the-owner-of-an-organizations-shared-subscription.md), 2026-12-07: one shared with an organization
   the caller and the owner are both active members of names its owner, `owner_id`; the operator's pool stays
   without owner; the row is named by its e-mail address, never by the member name, ADR-1892 §6c; one an organization
   owns carries that organization's ID as `owner_id` and that organization in `via`, ADR-1892).
   `shared` of `GET /v1/me/subscriptions`, per subscription: its record ID
   (the tool's label is `shared-` and its last eight characters, the random part of the UUIDv7; the page names it
   "Shared subscription" with its ID as a small second line, `NoName` of ADR-073, which keeps ID fragments off the
   main line of a screen; since [ADR-796](796-calm-pages.md) the ID is not on the page at all: a copy control beside
   the name hands it out), `via` (the pool, and only the organizations its use names that the caller and the owner are both active members of, §1), its newest
   reading **without the measuring device**, the hub's `state` and `fable_state` by the rule of a further subscription
   (ADR-081 §6), `mine` - per running window (`five_hour`, `week`, as ADR-103 §2 defines them) the caller's own
   requests, tokens, sessions, share of the tokens and estimated share of the quota (zero without use) - and `tasks`,
   the caller's tasks (with their organization, for the link) and their sessions on it in the running week, the newest
   use first - only tasks whose workgroup the caller reads (as `readable` of ADR-103 §5: a task of a workgroup the
   caller left is not named, its use still counts in `mine`), at most 100 sessions with `tasks_truncated` when that
   bound left some out (ADR-086 §2; the agent tool gives the flag - the page links to "Who used how much" instead,
   §4).
   No owner ID (amended by ADR-754: `owner_id` of an organization share), no name, no note, no address, no device, nothing of other people but the measured percentage of the whole subscription, which the provider reports for everybody together (amended by [ADR-896](896-workspace-members-see-the-use-of-the-workspace.md):
   the use of everybody of the caller's organizations is on "Who used how much", `mine` here stays the caller's own).
   The record itself
   (`GET /v1/subscriptions/{id}`) stays the owner's: the sealed name and use are never opened by anyone else.
3. **The figures count them.**
   Every figure of the page is the hub's (`GET /v1/me/subscriptions/summary`,
   [ADR-091](091-subscriptions-at-a-glance.md) §3e): its answer lists the same subscriptions with the source
   `shared`, by their ID, in "DFX Workspace", and counts them in the totals, the orders of "Sorted by", the
   preview and - from their samples - the course, so the chart "net free" (ADR-091 §3c) stays the figure the page
   shows.
   The course covers the whole requested span, also the time before the subscription was shared with the
   caller (2026-12-07): its samples are the measured percentages of the whole subscription, the same figure the
   list gives now, and the hub keeps no history of the use mirror to cut them by.
   The answer holds figures only: no
   reading, no device, no owner.
   (As decided on 2026-12-03 the raw route
   `GET /v1/me/subscriptions/history` gave their samples as `shared`, in pages with the own records; that route is
   gone with ADR-091 §3e, and its paging with it.)
4. **Web.**
   The rows join "DFX Workspace" (their use is never "measure only"): the headline "net free", "usable now x of
   y" and the next release count them like the own ones (ADR-091 §3b stays the one count).
   On level 2 they follow the
   own subscriptions apart, under "Used by your tasks, owned by others" (amended by ADR-754: grouped by organization,
   an organization share named "Subscription of <owner>"; amended by ADR-1892 §6c: by its e-mail address); level 3 shows their windows as for every
   subscription and a link to "Who used how much" (`/subscriptions/usage`), the one place of the user's own use of
   them and the user's sessions with their tasks (rule E-61, ADR-642; amended 2026-12-07 after the second review of
   #703: level 3 first repeated the user's use per window and the tasks, which "Who used how much" shows already).
   The web reads `mine`, `tasks` and `tasks_truncated` of the list no more; the agent tool keeps them (§5).
   Nothing
   is shown twice (06-web.md §12.3b).
   Amended 2026-12-26: the rows (levels 2 and 3) stand on `/subscriptions/all`, after the own ones in one list without groups, and each names its organization or the pool; "My subscriptions" keeps the totals ([ADR-796](796-calm-pages.md) section 13).
5. **Agent tool.**
   `subscriptions list` gives `shared` beside `subscriptions` (label, use, the last reading as for an
   own one without the device, state, `mine`, `tasks`, `tasks_truncated`); `subscriptions summary` and `subscriptions history` show the hub's figures, which
   count them in `workspace`, as the page (each under its label, `shared` true).
   (Amended by ADR-754: `shared` of
   `subscriptions list` is a list of groups `{org_id, org, subscriptions}`, the operator's pool last, and an
   organization share carries `owner_id`; amended by ADR-1892 §6c: every entry carries `title`, its e-mail address,
   and none the owner's member name.)
6. **Named the same everywhere.**
   A further record of another owner can serve the user's sessions only as one of
   `shared`, so wherever such a record appears - `subscriptions usage`, `session show` and `task usage` (ADR-103 §5),
   the page's sub-page "Who used how much", the web's list of the subscriptions that served a session (tab
   "Consumption", session detail) - it is named by its ID (the tool's label without `owner_id`; on the web "Shared
   subscription" with its ID), never by its owner, also when the list does not hold it (no longer shared; amended by
   ADR-788 §2 l: the list is no longer cut; amended by ADR-1892 §6c, below).
   The clients decide this from the record's `primary` flag alone, without
   reading the list.
   Another person's own (primary) subscription there (a task of theirs the user wrote in) stays named by its owner, as ADR-103 §3
   decided (amended by ADR-1892 §6c, below).

   Amended by [ADR-1892](1892-subscriptions-owned-by-an-organization.md) §6c and §6e: four things are told apart.
   - The ID says which record an entry means: `subscription_id` identifies the record, also a primary one, not always a single entry.
     The entries of a session are told apart by the owner at the use as well: a record that is transferred during the session can have two entries with the same ID.
     On the web, the list of "Who used how much" has the ID behind the copy control; the tab "Consumption" and the session detail show plain text without one.
     In the tool, an entry of another person's own (primary) record keeps its `owner_id`; one of another owner's further record has none.
   - The title is the e-mail address of the subscription, or its ID when no address opens for the reader; never its owner, also for another person's own record.
   - The address an entry carries: the hub returns each entry of another owner's record with `address`, and its title comes from it.
     An entry of a session (`session show`, `task usage`, the tab "Consumption", session detail) has it sealed for the session's organization.
     An entry of the use per person (`subscriptions usage`, "Who used how much") gets it in one of two ways.
     A subscription counts as one of the caller's workspace only once one of the caller's organizations whose sessions may use it holds its address; the entry carries the one sealed for the first of them that does.
     This holds also when only a colleague used the subscription and the caller has no session on it.
     For any other subscription of another owner, it is the address sealed for an organization in which the subscription served a session of the caller.
     The same applies to one the caller's sessions may use while none of those organizations holds its address: its entry names the caller's own use alone.
     A subscription without an address in either way is not listed.
   - The lookup in the list `GET /v1/me/subscriptions`: the tool titles only an entry of an older hub, which carries no address, by its row there, and by its ID when the list does not hold the record.
     The web titles another owner's entry by the address it carries.
     On "Who used how much" it takes the address of the entry's row in the list as long as the carried one is not open; a session's entry without an address is not shown.

## Consequences

- ADR-091 §5 ("Only the owner") is narrowed: the owner alone sees name, address, note, use and the people of an own
  subscription; a person whose sessions may use it sees its ID, its quota and their own use (amended by ADR-754: of
  one shared with an organization also its owner's ID; the pool names nobody; amended by ADR-1892 §6c: of every one
  its e-mail address, never the owner's member name; amended by
  [ADR-896](896-workspace-members-see-the-use-of-the-workspace.md): on "Who used how much" also the use of every
  person of the person's organizations on it, with the total).
- A user who is a member of an organization learns how many subscriptions the operator's pool and the shares of the
  organization hold and how full they are.
  That is the information the decision asks for; it names no person
  (amended by ADR-754: a share of the organization names its owner by ID to the organization's members).
- The token files of the platform devices (ADR-052) had no record ID to label them by and were visible to the holder of the role `operator` only, until they ended on 2026-12-27 ([ADR-538](538-a-runner-is-only-hardware.md) section 5a).
- A known limit ended with them: a second holder of the role `operator` could see and count one account twice, as another operator's pool record in `shared` and as the token file of the same account.
- An older hub sends no `shared`: the page and the tool show the own subscriptions only, as before.
- The answer of `GET /v1/me/subscriptions/usage` (ADR-103) keeps its `owner_id` of a subscription the caller used: its
  contract requires it and older clients read it.
  That is no new information (ADR-103 §3 gave it before this decision);
  the page and the tool show every further subscription of another owner by its ID (§6, which also says what its title
  is).

## Alternatives considered

- A new endpoint for the shared subscriptions: the page and the tool read `GET /v1/me/subscriptions` already; one more
  read per minute and a second scope to keep in step with the history for the same job.
- Only the subscriptions used in the current window (the scope of `GET /v1/me/subscriptions/usage`): refused by the
  decision (3) - the headline must say what the sessions may still use.
- Naming the owner: refused by the decision (2); reversed for organization shares by the owner's decision of
  2026-12-07 (ADR-754), the operator's pool stays without owner.
