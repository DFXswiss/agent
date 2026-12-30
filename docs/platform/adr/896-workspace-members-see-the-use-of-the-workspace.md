# ADR-896: Every member of a workspace sees the whole use of the workspace's subscriptions

Status: Accepted (2026-12-10)
Amended 2026-12-26 by [ADR-1189](1189-start-page-net-free.md) section 11: the chart "Token use per hour" (§6, §8) also stands on the start page, from the same reads and component.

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
   caller and the owner are both active members of, one an organization of the caller owns (ADR-1892), or the
   operator's pool while the platform log grants it to one of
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
   The subscription itself is named as [ADR-1892](1892-subscriptions-owned-by-an-organization.md) section 6c decides:
   by its e-mail address sealed for the reader's organization, never by its owner's member name, its ID behind the
   copy control; the sealed name and note of a record stay its owner's. The usage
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
   Amended 2026-12-26: that sentence reads "Another person's subscription: your own use only." now, and a subscription of the workspace says "A subscription of your workspace: the use of every member."; both stay visible.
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
   Each category, the caller's use of other subscriptions included, has one line per provider of its records (SUB-HOURS-PROVIDER), by the one mapping from a record's kind (`agent_hub.subscriptions.store.provider_of`), in the order of the course: categories first, then the providers by their ID.
   A provider the platform adds later gets its lines without a change here.
   The use of a record goes with the record (`ON DELETE CASCADE`, of either kind), so no line stands for a removed one and none is without a provider.
7. **Out of scope.**
   Until 2026-12-27 sessions also ran on the operator's token files (KOR-50), which have no rows in `hub.subscription_usage` (ADR-103 §1: the
   runner sent `subscription_id: null` for them), so neither the chart nor the overview can count their use of that time.
   (Amended by §8: the chart of a workspace counts it, from `hub.token_usage`.)
   (Amended by [ADR-2880](2880-the-token-use-per-hour-is-read-from-day-rows.md): this answer and that of §8 are read from stored day rows, with the same figures.)
8. **The whole workspace in the chart** (amendment of 2026-12-12, WS-HOURS).
   The owner on the page "My subscriptions",
   2026-12-12: "Ich will hier beim Tokenverbrauch den Gesamtverbrauch sehen, nicht nur meinen."
   The chart of §6 counted
   only subscriptions the page lists: the use of a member whose sessions ran on the member's own subscription, the
   member's API key or the platform's access was invisible to every other member (the measured answer of that day listed 74
   subscriptions of 2 people; three members with open tasks were missing).
   a. **Recording.**
   Every `usage` item - with or without a subscription record, whether `subscription_usage` keeps
      it or not - adds its delta to `hub.token_usage` per five-minute slot, session, person, access kind and model
      (hub migration `20261212095519_token_usage`, `agent_hub.subscriptions.tokens`): the slot and the person of
      `subscription_usage` (`triggered_by` when that person wrote a prompt of the task, else the session's owner), the
       session's organization, and the access kind - `pool` (the operator's pool records; until 2026-12-27 also token files),
      `own_subscription` (a record of the session's owner whose use is the own sessions), `shared` (a record released to the session's
      organization), else by the runner's `access_origin` and the session's `model_access`: `platform`, `own_key`,
      `own_subscription`, `unknown` for an older runner that names nothing.
      Corrected on 2026-12-29: a named record that may not serve the session, for example because its release ended before the usage arrived, counts as `unknown` and no longer by `access_origin`, which says only what the session ran on when the runner handled the usage.
      Without a record, `own` is told by the cost basis of the item (`list_price`: `own_key`, `subscription_equivalent`: `own_subscription`), because the hub may hear of a change of the session's access after its usage.
      The runner is unchanged: every field was
      already in the item.
      The migration takes the rows of `subscription_usage` over slot by slot; the use on any other
      access has no time before it (the counters of ADR-477 are totals) and is counted from it on.
   b. **The answer.**
   `GET /v1/orgs/{org}/usage/hours` (`org:member`): per hour of the span of §6 the tokens of every
      session of the organization, one line per person (the largest first) and one per access kind, the hour's total
      and the span's total, all summed by the hub (03-api.md §4.8).
      A bar has at most four parts, one per series
      colour of the theme: a split with more than four lines comes with the hub's sum of all lines after its first
      three (`people_rest`, `categories_rest`), which the client draws as one part ("n further people").
      The web client draws it on "My subscriptions" and on the start page (ADR-1189 §11) for
      the active organization, split per person (the default) or per access kind, with the total and the first people
      above the bars and the link to "Who used how much" (06-web.md §4.0).
   c. **Who sees what.**
   As §2: every active member of the organization sees the whole use of its sessions, every
      person by user ID, named from the member list.
      A member's own subscription stays the member's outside the
      workspace: only the sessions of this organization count (`org_id`), so the member's use for tasks of another
      organization - or of a personal workspace - is never shown here.
      A non-member gets `404 not_found`.
   d. **The figures of "Who used how much", per organization.**
   `GET /v1/me/subscriptions/usage` has no organization
      filter: it counts the use of a listed subscription by the sessions of every organization (of an own one: all of
      them).
      The chart counts only the sessions of its organization.
      So per organization: the subscription part of the
      chart equals that page's use by this organization's sessions for the same span (one slot, one person, one rule);
      a person active in two or more organizations sees more on that page than in the chart of one of them.
      The chart
      adds the use on access that page does not list - a member's own subscription that is not listed for the viewer,
       an API key, the platform's access, and for the time until 2026-12-27 the operator's token files.
      The chart's note says so.
   e. **Feature switch.**
   The route and the chart are behind `workspace_usage` (ADR-906 §11, `src/agent_hub/features.json`); off, the route is no route and the page draws the chart of §6.
      The recording of
      a. is not behind it, so a period switched on later already has its history.

## Consequences

- A member of an organization learns who in that organization used how much of the organization's shared
  subscriptions and of the operator's pool, per session as well.
  The owner of a shared subscription learns nothing
  new.
  Members of other organizations that share the same pool subscription stay invisible to each other.
- `GET /v1/me/subscriptions/usage` lists more subscriptions for a member (the workspace's, when used), each with its
  people and their sessions: the answer grows with the organization's use.
  Its bound of subscriptions grows from 1000
  to 6200 (since 2026-12-27 6400; `usage.MAX_ANSWER`: 200 own records of each agent program, the workspace up to the
  5000 of the list, `shared.SHARED_ANSWER`, and 1000 others); like the list
  (ADR-788 section 2 l), an answer above it is logged (`subscriptions_usage_over_answer`)
  and never cut - what a member may see is shown, and a workspace that large must page the answer first.
  The bound of
  10 000 people per subscription and of 500 sessions per person (`by_session`) is unchanged.
- Contract change SUB-WORKSPACE: `workspace` in every entry of the usage answer, `lines` in the hours answer.
- §8: contract change WS-HOURS (the route, its read log, `features.workspace_usage`); one row of `hub.token_usage` per
  slot, session, person, access kind and model in use - about as many as `subscription_usage` holds, plus the use on
  other access -, read by the index (`org_id`, `slot`) for at most 92 days.
  Every member of an organization learns
  how much each other member used on any access for the organization's tasks; nobody learns anything of another
  organization.
  "Who used how much" itself still lists subscriptions only; the chart is the place of the whole use.

## Alternatives considered

- Totals only, no persons (option A of the question of 2026-12-10): the owner asked for everything, names included.
- A total only for admins or the operator (option B): the owner gave it to every member of the workspace.
- Showing the use by sessions of every organization on a pool subscription: crosses organizations; a member cannot
  read the names of another organization, and nobody asked for it.

## Deviation from DESIGN.md

None.
