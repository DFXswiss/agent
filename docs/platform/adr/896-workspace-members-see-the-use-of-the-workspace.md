# ADR-896: Every member of a workspace sees the whole use of the workspace's subscriptions

Status: Accepted (2026-12-10)

- [KONZEPT](../KONZEPT.md): [E-75](../KONZEPT.md#e-75), [E-30](../KONZEPT.md#e-30), [E-31](../KONZEPT.md#e-31), [E-61](../KONZEPT.md#e-61)
- Deviates from DESIGN.md: no
- Summary: A subscription of another owner that the caller's sessions may use through one of the caller's organizations (ADR-703, the rule of ADR-788) is a subscription of the caller's workspace:
  the caller sees its whole use by the sessions of those organizations - the total, every person with their figures and sessions, named as the organization's member list names them - on "Who used how much" and in `subscriptions usage`, and the bar chart "Token use per hour" counts the use of everybody on every subscription the page lists, one series per category and provider;
  a subscription outside the caller's workspaces keeps the rule of ADR-103 §3

Amends [ADR-103](103-subscription-usage-per-person.md) §3, [ADR-703](703-subscriptions-my-tasks-may-use.md) §2 and
[ADR-091](091-subscriptions-at-a-glance.md) §5 (as amended by ADR-703 and ADR-754), and the bar chart of SUB-HOURS
(06-web.md §4.0, 03-api.md §4.8).

## Context

The bar chart "Token use per hour" of "My subscriptions" counted the use of the caller's own subscriptions and the
caller's own use of other owners' subscriptions (ADR-103 §3).
For a member whose sessions run mostly on the
organization's shared subscriptions and the operator's pool - 64 subscriptions in "DFX Workspace · Claude", nearly all
of other owners - the chart showed a small part of the load the line "net free" above it shows.
The owner reported on
2026-12-10: "dass die Tabelle mit dem Diagramm, mit dem Verbrauch nur meinen eigenen Verbrauch anzeigt und gar nicht
den Gesamtverbrauch vom DFX Workspace."

Three accepted rules forbade the total: ADR-103 §3 ("with the caller's row only and no total", "Organizations and
admins see nothing more here"), ADR-703 §2 ("nothing of other people but the measured percentage of the whole
subscription") and ADR-091 §5 ("nothing of other people's use").
Asked which way to go, the owner decided on
2026-12-10:

> "alle workspace mitglieder müssen alles aus diesem workspace sehen. alles, auch den namen"

## Decision

1. **The workspace.**
   A subscription of the caller's workspace is one the caller's sessions may use through an
   organization the caller is an active member of: the scope of `shared` (ADR-703 §1, the one rule of ADR-788,
   `agent_hub.subscriptions.shared.usable_by`) - a further record of another owner whose use names an organization the
   caller and the owner are both active members of, or the operator's pool while the platform log grants it to one of
   the caller's organizations.
   Its **workspace organizations** for the caller are those organizations (`Shared.orgs`,
   the ones of the pool `Shared.pooled`).
   No second rule is added: what a session may be placed on is what its member
   sees.
2. **Everything of the workspace's use.**
   For such a subscription the caller sees every use by the sessions of its
   workspace organizations (`hub.subscription_usage.org_id`) and the caller's own use, exactly as an owner sees the
   use of an own subscription: the total, every person with requests, the four token counts, their sum, the sessions,
   the share of the tokens and the estimated share of the quota, and every person's sessions (`by_session`, ADR-103
   §5).
   The shares stay those of all tokens on the subscription in the span (ADR-103 §2), so they compare with the
   measured use.
   The use by sessions of an organization that is not one of the caller's workspace organizations stays
   hidden (the pool serves several organizations; each sees its own).
3. **Names.**
   Every person is named as the member list of an organization of the caller names them - the active one
   first, then every other organization of the caller and every one a shared subscription is usable through
   (`personName`, `nameOrgs` of the page); the hub sends user IDs, never names (ADR-073: names are sealed with the
   organization's key); the caller reads them in that organization anyway.
   The owner's naming of the subscription itself stays that of ADR-754
   (an organization share by its owner's member name on "My subscriptions", the pool without owner; "Who used how
   much" by ID behind the copy control): the sealed name, address and note of a record stay its owner's. The usage
   answer carries, as it always did for another owner's subscription the caller used, the record's `owner_id`; the
   clients show no owner for a further record there (ADR-703 section 6), so the pool stays without owner on the page.
4. **Outside the workspace nothing changes.**
   Another owner's subscription that is not usable through one of the
   caller's organizations - another person's primary record a prompt of the caller ran on, a further record released
   no more - keeps ADR-103 §3: listed when the caller used it in the span, with the caller's row only and no total.
5. **"Who used how much"** (`GET /v1/me/subscriptions/usage`, the pages of ADR-796, `subscriptions usage`): each
   subscription of the workspace that anybody of its workspace organizations (or the caller) used in its span is listed
   with `workspace: true`, its `total` and its people; the page shows the total and names the people, and no longer
   says "you see your own use only" for it.
   An own subscription is `own` as before; `workspace` is false for it.
6. **The bar chart "Token use per hour"** (SUB-HOURS): per hour the tokens of everybody's use of every subscription
   the page lists, in one series per category and provider - the lines of the course "net free" (`FreeChart`): "DFX
   Workspace · Claude", "View only · Claude" -, stacked, in the same colours and legend, the data table with one column
   per series.
   The page orders the bars by the course's lines (a line of the course the hours do not hold is one
   without use), so every line keeps its position and colour; the hub's other lines follow.
   An own record counts in
   its category as the summary puts it (`workspace` when it is primary, its use names the pool or an organization or it
   does not verify by the hub's own verdict, else `view`), a workspace subscription in `workspace` with the use of §2.
   The caller's own use of a
   subscription the page does not list (§4) is a series of its own, "Other subscriptions (your use)", so the chart
   stays complete for the caller.
   The hub sums (`lines` of `GET /v1/me/subscriptions/usage/hours`); the browser sums
   nothing.
7. **Out of scope.**
   The operator's token files (KOR-50) have no rows in `hub.subscription_usage` (ADR-103 §1: the
   runner sends `subscription_id: null` for them), so neither the chart nor the overview can count their use; that
   needs a change of the runner.

## Consequences

- A member of an organization learns who in that organization used how much of the organization's shared
  subscriptions and of the operator's pool, per session as well.
  The owner of a shared subscription learns nothing
  new.
  Members of other organizations that share the same pool subscription stay invisible to each other.
- `GET /v1/me/subscriptions/usage` lists more subscriptions for a member (the workspace's, when used), each with its
  people and their sessions: the answer grows with the organization's use.
  Its bound of subscriptions grows from 1000
  to 6200 (`usage.MAX_ANSWER`: 200 own records, the workspace up to the 5000 of the list, `shared.SHARED_ANSWER`, and
  1000 others); like the list (ADR-788 section 2 l), an answer above it is logged (`subscriptions_usage_over_answer`)
  and never cut - what a member may see is shown, and a workspace that large must page the answer first.
  The bound of
  10 000 people per subscription and of 500 sessions per person (`by_session`) is unchanged.
- Contract change SUB-WORKSPACE: `workspace` in every entry of the usage answer, `lines` in the hours answer.

## Alternatives considered

- Totals only, no persons (option A of the question of 2026-12-10): the owner asked for everything, names included.
- A total only for admins or the operator (option B): the owner gave it to every member of the workspace.
- Showing the use by sessions of every organization on a pool subscription: crosses organizations; a member cannot
  read the names of another organization, and nobody asked for it.

## Deviation from DESIGN.md

None.
