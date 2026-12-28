# ADR-103: Who used how much of my subscriptions – tokens per person and subscription, an estimated share of the quota

Status: Accepted (2026-11-26); §4 note 2026-12-04 (how much is left is the hub's summary, ADR-091 §3e);
amended by ADR-703 (2026-12-03): §3 and §5 - a subscription of another owner the
caller's sessions may use is shown apart and named by its ID, never by its owner; amended by ADR-754 (2026-12-07):
the note of ADR-703 - the list of "My subscriptions" gives the owner's ID of an organization share, this page none;
amended by [ADR-1892](1892-subscriptions-owned-by-an-organization.md) section 6c: both name every subscription by its
e-mail address, never by its owner's member name;
amended by ADR-796 (2026-12-08): §4 and §5 - the presentation of the page: a calm landing page with a full list and a
page per subscription instead of one table per subscription, the ID behind a copy control; what is shown is unchanged;
amended by [ADR-896](896-workspace-members-see-the-use-of-the-workspace.md) (2026-12-10): §3 - every member of a
workspace sees the whole use of the workspace's subscriptions by the sessions of its organizations, with the total and
every person; §7 added on 2026-12-11 (the owner's decision): the page lists the people across subscriptions, the
subscription is a detail;
section 6 added on 2026-12-25: sums per hour for the windows of a shared subscription;
amended by [ADR-1882](1882-review-2-prefers-the-accepted-second-program-model.md) (section "Amendment of 2026-12-27: every subscription is an equal record"): §1, §3 and §5 - no record is a primary one, a row is kept for every record with the own use of the session's person;
section 8 added on 2026-12-27: the sessions only for one subscription, a session or a task;
amended by [ADR-796](796-calm-pages.md#amendment-2026-12-26-explanations-stand-behind-the-i-symbol) (2026-12-26): §4 and §7 - the sentences that explain the usage through DFX access and the unit stand behind the i symbol

- [KONZEPT](../KONZEPT.md): [E-30](../KONZEPT.md#e-30), [E-31](../KONZEPT.md#e-31), [E-04](../KONZEPT.md#e-04)
- Deviates from DESIGN.md: no
- Summary: Who used how much of my subscriptions: the runner names the subscription record of each `usage` item, the hub keeps tokens per subscription, person, session and five minutes;
  the sub-page "Who used how much" of "My subscriptions" (`/subscriptions/usage`) and `subscriptions usage` show tokens, sessions and an estimated share of the quota per person for the running 5-hour window, the week or a chosen span;
  the owner sees everybody, everybody else their own use (amended by ADR-896: a member of a workspace sees everybody of the member's organizations on the workspace's subscriptions, with the total); since 2026-12-04 also which subscription served each session, with every detail (section 5)

Builds on [ADR-090](090-every-subscription-logged-in-centrally.md) (subscriptions as records, `use.orgs`, the
readings), [ADR-091](091-subscriptions-at-a-glance.md) (the page "My subscriptions") and
[ADR-083](083-who-speaks-in-a-shared-session.md) §2 (`triggered_by`, the consumption per person through DFX access).
Work package KOR-75.
No new rule of the concept: the owner asked for an overview within
[E-30](../KONZEPT.md#e-30) and [E-31](../KONZEPT.md#e-31).

## Context

The owner of several Claude subscriptions switched them on for an organization (`use.orgs`, ADR-090 §3).
The sessions
of colleagues, and of agent accounts, now draw on the same 5-hour and weekly quotas.
The owner asked on 2026-11-26 for
an overview "where I see which of my colleagues used how many tokens, or how much of the subscription".
The hub knew
the tokens per session (`hub.usage_counter`), the person behind a request (`triggered_by`, ADR-083 §2) and the newest
reading per subscription (`hub.subscription_quota`, the owner's `quota_snapshot`), but not which subscription served a
request: only the runner knew it (the pool binding `sub-<id>`, or the owner's own record).

The provider measures the quota per subscription only; nobody measures it per person.

## Decision

### 1. The runner names the subscription of a request, the hub keeps tokens per subscription and person

- The `usage` outbox item gains `subscription_id` (record ID or null), sent only to a hub whose device state has
  `subscriptions.api >= 2` (an older hub refuses unknown fields).
  Corrected on 2026-12-27: the record is the one whose credential served the very request (`agent_runner.model.served`).
  Every delivered credential names the record it was opened from, the guest's gateway names it in the `usage` record of each request that credential served, and the central relay names it in its answer (guest change `USAGE-SERVED-BY`).
  Until then the runner read what the session ran on when it processed the record, so usage that came after a move counted for the subscription the session had moved to.
  The runner takes a named record only when it delivered or resolved that record for the session (`runner.session.held_records`), as far as it knows the whole set; any other gives null.
  An access without a record (a key; until 2026-12-27 also a token file of the operator) gives null.
  An older guest or relay names nothing: its usage counts for the session's record while the session held exactly one, else for none, because the session may have moved since; nothing is guessed.
  Where the runner cannot name the subscription, the item says so (`subscription_unknown`, to a hub with `subscriptions.usage_unknown`), and the hub keeps the access kind `unknown` instead of deriving a wrong one from `access_origin`.
  Deltas of different
  subscriptions are never merged into one item.
- The hub (handler after the usage base handler) adds the item's requests and four token counts to
  `hub.subscription_usage` (migration 0042): one row per record, five-minute slot of the request time, person and
  session.
  The person is `triggered_by` when that person wrote a prompt of the session's task (the rule of the
  charges), else the session's owner.
  A row is kept only when the record may serve the session: a record of
  the session's owner that serves the owner's own sessions (since 2026-12-27; before, the one primary record), or a record whose use mirror names the session's organization or the pool.
  A wrong or
  foreign record is dropped silently, so a device can neither refuse an item nor book it to someone else's
  subscription.
  The rows go with their record; no content, no token, no name.

### 2. The answer: windows, a chosen span, an estimated share

`GET /v1/me/subscriptions/usage?period=five_hour|week|range[&since&until]` (03-api.md §4.8):

- `five_hour` / `week`: the **running window of each subscription**, from its newest reading's `resets_at` minus 5 h /
  7 d until now; `measured` carries that window's `used_percent`, `resets_at` and the time of the reading.
  Without such
  a reading (none, unreadable, no reset, reset passed) the last 5 h / 7 d count and `measured` is null.
- `range`: a span the user chooses (at most 92 days); the provider measures no quota for it, so `measured` is null.
- Per person: requests, input, output, cache read and cache write tokens, their sum, the distinct sessions,
  `token_share` (the person's tokens over all tokens on that subscription in the span) and
  `estimated_percent` = `token_share` × `measured.used_percent`.
  It is labelled **estimated** everywhere: it splits the
  measured use – including use outside the platform and the provider's own weighting of token kinds – in proportion
  to the tokens the platform saw.
- Spans are exact to five minutes (the slot of the start counts whole).

### 3. Who sees what

- The **owner** sees every own subscription (also unused ones) with every person and the total.
- **Every person** sees their own use of other people's subscriptions: such a subscription is listed when the caller
  used it in the span, with the caller's row only and no total.
- Organizations and admins see nothing more here.
  Numbers only.
- Since 2026-12-04 (section 5) every reader of a task (`task:read`) also sees, per session of that task, which
  subscription records served it - their IDs and owners and the session's figures on each -, also a record of another
  person; the owner's task of that day sets this rule ("the task's readers see its sessions' subscription names and
  figures; never a token or credential").
  The name of a record stays sealed: a reader's client names only the reader's
  own records and calls another person's "subscription of <owner>" (amended by
  [ADR-703](703-subscriptions-my-tasks-may-use.md) §6: another owner's further record as "Shared subscription" with its
  ID, never by its owner; amended by
  [ADR-1892](1892-subscriptions-owned-by-an-organization.md) §6c: each by its e-mail address or the reason there
  is none, never by its owner).
  Until 2026-12-27 another person's primary record stayed "subscription of <owner>"; every subscription of another owner is named alike now.
  Corrected on 2026-12-27: `primary` says the same for the subscriptions of both programs.
  It is true for the one record of a person, of either program, that a form without an ID means, also another person's, and false for every one an organization holds.
  A transferred one is named by its owner at the use: it is that person's record only while that person still holds it, and the use per person lists each subscription once.
  That owner is taken from the use the caller sees inside the entry's own window, also for a subscription of the workspace, and rights and use are read in one snapshot.
  The person who gave it away still sees the own use of the time before, with the own row only: `own` is true only for a subscription the person holds now.
  Before, the use per person named another person's own one of the second program as a further one, and the use per session named an organization's record of that program as a person's own one.
  The overview of this section
  is unchanged; its per-session breakdown (`by_session`) lists only sessions of rows the caller already saw, and a task
  title only where the caller reads the workgroup.
- Amended by [ADR-703](703-subscriptions-my-tasks-may-use.md): every subscription of another owner the caller's
  sessions may use (the operator's pool, an organization's share) is also listed apart on "My subscriptions", used or
  not, with its measured use - never its owner (amended by
  [ADR-754](754-the-owner-of-an-organizations-shared-subscription.md): there, one shared with an organization names its
  owner; on this page it stays named by its ID; amended by ADR-1892 §6c: both name it by its e-mail address or
  the reason there is none), nothing of other people's use; the caller's own use of it and the
  caller's sessions with their tasks stay here, on "Who used how much" (rule E-61; `subscriptions list` gives them
  per subscription as well).
- Amended by [ADR-896](896-workspace-members-see-the-use-of-the-workspace.md) (2026-12-10, the owner: "alle workspace
  mitglieder müssen alles aus diesem workspace sehen. alles, auch den namen"): a subscription of another owner the
  caller's sessions may use through one of the caller's organizations (the scope of `shared`, ADR-703 §1) is one of the
  caller's workspace.
  The caller sees it like an own one - the total and every person with their sessions - for the use
  by the sessions of those organizations and the caller's own; the clients name the people by the organization's
  member list.
  Every other subscription of another owner keeps the rule above (the caller's row only, no total).

### 4. Where

- Web: the page "My subscriptions" gains the section "Who used how much": the period (5-hour window, week, choose) and
  per subscription a table person × tokens × sessions × share × estimated share, the measured value and its age, the
  total for own subscriptions.
  Below it, the usage through DFX access per person from the organization's billing
  (ADR-083 §2, the last 30 days) with a link to the settings section "Credit and usage" – reused, not rebuilt.
  2026-12-02: the section moved to the sub-page `/subscriptions/usage` of "My subscriptions" (linked both ways,
  06-web.md §4.0), unchanged; with many subscriptions it made the page too long. 2026-12-04
  ([ADR-642](642-every-view-in-one-place.md), rule [E-61](../KONZEPT.md#e-61)): the usage through DFX access per person
  is shown on the page "Credit and usage" of the organization (`/o/:org/billing`) only; the sub-page keeps the sentence
  what it is and the link there.
  Amended 2026-12-26: that sentence stands behind the i symbol of its heading (`subusage.dfx.info`), the link stays visible.
  Amended by [ADR-796](796-calm-pages.md) (2026-12-08, presentation only; 06-web.md §4.0 describes it): the page no
  longer shows one table per subscription with every session open.
  `/subscriptions/usage` opens with the figures the
  hub's answer gives (its subscriptions, the ones it lists people for, the ones it lists none for – no
  "full" count, a state the hub does not deliver: rule E-58) and the ten fullest subscriptions in use, one row each
  (the measured use as a bar, the reset, the three people who used most); `/subscriptions/usage/all` is the full
  list with search, order and filters; `/subscriptions/usage/:subscription` is one subscription with its measured
  value and its age, its total and its people – tokens, share and estimated share per person, the tokens by kind and
  the sessions behind a disclosure each.
  The period stands in the address of all three.
  Nothing of the answer is
  left out.
  Amended by §7 (2026-12-11): the landing page lists the people, the subscriptions are a detail.
- Agent tool (E-04): `agent-platform subscriptions usage [--period five_hour|week|range] [--since] [--until]`, also
  reachable through the MCP server (`search`/`run`, KOR-63); own subscriptions carry the name and address as `list`
  shows them; `dfx_access` names `agent-platform billing --org`.
- 2026-12-04 ([ADR-091](091-subscriptions-at-a-glance.md) §3e): this overview says who used how much, never how much
  is left.
  "How much is left" - "net x% free", "usable now: x of y", the next release, when it is free again - is the
  hub's `GET /v1/me/subscriptions/summary`, shown alike by the page "My subscriptions" and `agent-platform subscriptions
  summary`; neither `estimated_percent` nor the windows of `subscriptions list` are added up into such a figure.

### 5. Change 2026-12-04: which subscription served each session, with every detail

The owner on 2026-12-04, on the overview that counted only per person and subscription: "das ist ein bug! sofort
beheben lassen, ich will alle details wissen".
`session show` of a main session showed `model_access: subscription`
but no subscription, `task usage` only tokens per model, `subscriptions usage` only per subscription and person -
although `hub.subscription_usage` keeps every row per session.

- **Per session** (`agent_hub.subscriptions.sessions`): `GET /v1/sessions/{session}` and every session row of `GET
  /v1/tasks/{task}/consumption` carry `subscriptions {access, current, served, unattributed_tokens}`: every record that
  served the session, the latest use first, with owner, `primary`, first and last use (exact to five minutes),
  requests, the four token counts, their sum and `token_share` of the session's tokens; `current` the record of the
  latest use while the session's access is `subscription` and the session has not ended, else null (the access names
  what it runs on instead);
  `unattributed_tokens` the session's tokens no row holds.
  Right `task:read`: every reader of the task sees the record
  IDs and figures, never a name or a token.
- **Per person and session**: `GET /v1/me/subscriptions/usage` adds per person `by_session` (session and task ID,
  `readable` with the `wg_id` and `org_id` (else null) when the caller reads the session's workgroup, first and last
  use, requests and tokens;
  at most 500, the latest first, `by_session_truncated`) and the filters `session` and `task`, which narrow the
  breakdown and leave out people and subscriptions without such use; the figures stay those of the whole span.
  Amended by §8 (2026-12-27): the breakdown comes only for one `subscription`, a `session` or a `task`.
- **Names**: the hub has none.
  The agent tool and the web client name an own record as "My subscriptions" /
  `subscriptions list` do (opened only when an own record served), another person's by its owner (amended by
  [ADR-703](703-subscriptions-my-tasks-may-use.md) §6: another owner's further record by its ID, never by its owner;
  until 2026-12-27 another person's primary one stayed named by its owner; amended by ADR-1892 §6c: each by its e-mail
  address, never by its owner's member name), and say `none` with
  the access for a session on no subscription; `subscriptions usage` names the task's title where the user reads the
  workgroup.
  `session show`, `task usage` and `subscriptions usage [--session] [--task]` show it all; the web shows it in
  every session row of the tab "Consumption", on the session detail page and, below each person, the latest ten
  sessions on the sub-page "Who used how much" (a fixed small list; the agent tool lists every one).
  The tab
  "Sessions" of the task page shows no second copy: the tab "Consumption" is the usage view of the task's sessions
  (06-web.md §12.3b, one presentation per piece of information).
  The web names a record, never shows its ID (E-19);
  amended by [ADR-703](703-subscriptions-my-tasks-may-use.md) §6: another owner's further record is "Shared
  subscription" with its ID, never its owner.
  Amended by [ADR-796](796-calm-pages.md) (2026-12-08): on the pages of
  "Who used how much" the sessions of a person are a list on the page of the subscription, behind a disclosure – ten
  at first, the rest by the list's own control, no longer "the latest ten" only –, and the ID of a shared
  subscription and of a session is handed out by a copy control beside the name instead of being shown.
  Amended 2026-12-26 by [ADR-1516](1516-open-pull-request-overview-from-an-organization-setting.md) section 12: the target is the first ten sessions and one link "Show all {n}" to their list page.
  The list's own control for the rest stays only until the pull request of this area.
- **Root cause of missing rows**: the runner took the record of a request from volatile state.
  The renewal drops the
  pool binding of every session that is not live any more (`model.operator.prune`: suspended, stopped, failed), while
  the journal can still hand over requests of that session; only `runner.operator_origin` was left, so those requests
  were sent with `subscription_id: null` and the hub kept no row.
  The runner now names the pool entry from the label and
  access key the last resolution stored (`runner.session.model_label`/`model_key`, runner migration
  `0068_session_model_label`), which survive the binding, a pause and a restart; a session resolved before those
  columns keeps the former rule.
  Rows lost before this change are not restored; `unattributed_tokens` shows them per
  session.
  The record is still taken when a request is handed over, not when it was sent: a request of the pool period
  handed over after the session moved to another access counts for the access it moved to (before: for none).
  Replaced on 2026-12-27 (section 1): the request itself names the record that served it, so neither the binding, the label nor the session's present access decides any more.
- `hub.subscription_usage` gains an index on `session_id` (hub migration `0078_subscription_usage_session`), so the
  session and task reads do not scan the table.

### 6. Change 2026-12-25: sums per hour for the windows of a shared subscription

`GET /v1/me/subscriptions` in its full form (the agent tool's `subscriptions list`) names the caller's use of every shared subscription in its running five hours and its running week, with the share of everybody's tokens.
It summed everybody's five-minute rows of those windows on every request, so its time grew with the use of all people ([V10](../hub-call-inventory/V10.md), ADR-1191).

- **What is kept.**
  `hub.subscription_usage_hour` (hub migration `20261225031248_subscription_usage_hour`) holds per subscription, UTC hour, person and session the sums of the five-minute rows and the newest slot among them.
  A trigger of `hub.subscription_usage` adds every insert and update in the same transaction, also those of the previous hub code, which runs on the new schema unchanged.
- **What a request reads.**
  A window is read in three parts that never overlap (`agent_hub.subscriptions.usagehours`): the five-minute rows from its start to the first whole hour, the sums from there to the hour of now, and the five-minute rows of that hour.
  So the figures stay exact to five minutes, as before.
- **The rows stored before.**
  The migration sums nothing, because its statement would grow with the stored use.
  The job `subscriptions.fill_usage_hours` sums one hour per transaction, backwards from the start of the release over eight days, a day more than the longest window.
  It runs at the first start before the hub serves requests, never in a request.
- **Correct at every moment.**
  One row (`hub.subscription_usage_hour_fill`) holds from which hour on the sums are complete.
  Every request reads that mark in the same statement as the figures and takes each hour before it from the five-minute rows.
  An hour the job could not take, or another hub process still sums, is therefore read as before and never shown too small.
  A mark per subscription was not needed: the job sums an hour for all subscriptions at once.
- **A late row beside the back-fill.**
  The trigger holds a shared lock of an hour the back-fill has not reached, the back-fill the exclusive one, which it only tries; it never waits for a writer.
- **Why the session is in the key.**
  One row per subscription and hour would be written by the push of every session on it, so unrelated pushes would wait for each other and could deadlock.
- **After a restore.**
  A backup carries neither table: the trigger sums the restored rows, and the job fills again.
- **Open: the number of hour rows is the limit to watch.**
  The sums have one row per subscription, hour and session, so the time of the request grows with the hour rows of its windows: with the subscriptions, and with the sessions each of them serves in an hour.
  Short sessions only make more of these rows.
  In a test VM the request stayed within 100 ms (at most 87.9 ms) with 342,656 hour rows of eight days, about 300,000 of them in the running week ([V10](../hub-call-inventory/V10.md)).
  Production, 2026-12-25 06:30 CET, the last seven days of all owners together: 82 subscriptions and 75,073 five-minute rows, which make 25,672 hour rows, about a twelfth of that.
  So the sums hold about 3 times fewer rows than the five-minute rows in production (2.92), because its sessions are short.
  The repair, not built and not due at these figures: a second table with the totals per subscription and finished hour for everybody's tokens; this table then serves only the caller's own rows.

### 7. Change 2026-12-11: one row per person, the subscription is a detail

The owner on 2026-12-11, on a screenshot of the landing page in the 5-hour window (one row per subscription with its
fill, its reset and "Joshua 52,7 %, du 47,3 %"), verbatim: "diese darstellung macht überhaupt keinen sinn, ich will
wissen welcher mitarbeiter wieviel kontigent verbraucht hat, von welchem abo er es verbraucht hat ist absolutes
detail".

- **The unit: percent of one subscription's quota.**
  The hub (owner rule of 2026-12-10: nothing is computed in the
  browser) adds to `GET /v1/me/subscriptions/usage` the required `people` and `people_total` (contract change
  USAGE-PER-PERSON): per person across every subscription of the answer the sums of the counts, the distinct sessions,
  `quota_percent` – the sum of the person's `estimated_percent` (§2) over the subscriptions with a measured window, so
  100 means one full window of one subscription, comparable across subscriptions and periods –, `quota_share` (the
  person's share of everybody's `quota_percent`), `token_share` (of everybody's tokens) and `subscriptions` (the
  person's figures per subscription, the largest estimated share first).
  Order: `quota_percent` descending (null last),
  tokens, user ID.
  Without a measured window - always for a chosen span - `quota_percent` is null and the order is by
  tokens.
  It stays an **estimate**, as §2 says.
  A person is listed when listed in any entry, with what §3 lets the
  caller see there; an agent account is a person of its own.
  Under the filter `session`/`task` (§5) the people are
  built from the entries the filter keeps: a person counts only the entries the person is kept in, and the shares and
  `people_total` are over the people kept.
- **The page** (06-web.md §4.0): `/subscriptions/usage` opens with the figures of the people (people with use, consumed
  in total, who consumed most), one sentence that explains the unit, and the ten people who consumed most – name, the
  share of everything consumed as a bar with its value as text, "≈ x % of one subscription", tokens and sessions –;
  which subscriptions a person used is closed until asked for.
  `/subscriptions/usage/people` is the full list of the
  people.
  The view per subscription (`/subscriptions/usage/all` and the page of one subscription) stays, reached only
  through a secondary link ("Show by subscription"), as do the unused subscriptions.
  Amended 2026-12-26: the sentence that explains the unit stands behind the i symbol of the page's heading (`subusage.figures.info`).
- **Agent tool**: `subscriptions usage` passes `people` (named and marked like the people of an entry) and
  `people_total` on, with `unit`, the sentence of the unit.

### 8. Change 2026-12-27: the sessions only for one subscription, a session or a task

`GET /v1/me/subscriptions/usage` listed every session of every person on every subscription (§5).
With the use of a week in production the answer held 8,342 sessions in 4.7 MB and took up to 483 ms, against the bound of 100 ms for every request (ADR-1191).
Reading 20 subscriptions per statement brought it to 141.7 ms; what was left was the sessions themselves, which no page showed: only the page of one subscription lists them.

- **`by_session` comes only for a request that asks for it**: with the new query parameter `subscription` (that subscription's entry alone, with `people` and `people_total` over it) or with the filters `session` and `task` of §5.
  Every other request gets the same figures as before without the lists; `sessions` still counts them.
- **The figures come from the sums per hour** (§6), with the five-minute rows only at the edges of a span, so they stay exact to five minutes.
  The sums name no organization, so whose use a member sees (ADR-896) is decided by the session's organization, from which the hub writes that of the five-minute rows.
- **A long span over all subscriptions** is ordered since §9.
  At the volume of production the running windows, one subscription and one task are answered within 100 ms.
  `period=range` over all subscriptions still grows with the sessions of its span and took up to 233.0 ms for 30 days and 902.2 ms for 91 days ([M-PR3339](../hub-call-inventory/M-PR3339.md)); one subscription took at most 60.6 ms for 91 days.
- **The clients**: the page of a subscription asks for its subscription, `subscriptions usage --subscription <id>` as well.
  Without one of the three the tool shows `by_session` as null and says how to get it.
- **Mixed versions**: an older hub refuses the unknown parameter, and both clients ask once more without it.
  An older client shows no list of sessions unless it asks with `session` or `task`; every figure stays (SUB-USAGE-SESSIONS).

### 9. Change 2026-12-27: a chosen span is ordered and its answer fetched

`period=range` covers up to 92 days, so its figures grow with every session of the span and cannot be made inside one request within 100 ms (§8, ADR-1191).
Sums per day would shorten the reads but not the distinct sessions of each person over all subscriptions, which are counted from the sessions themselves.
So the request accepts and returns, as the summary does ([ADR-2721](2721-read-the-course-from-prepared-rows-only.md), point 10).

- **`order=new`** leaves an order and is answered at once with `order {id, state}` and without figures (`subscriptions`, `people` and `people_total` null).
  The client asks again with that ID and its other parameters unchanged until the answer holds the figures (SUB-USAGE-ORDER).
- **The orders are those of the summary** (`agent_hub.subscriptions.orders`): one thread makes them, and those of the token use per hour ([ADR-2880](2880-the-token-use-per-hour-is-read-from-day-rows.md), point 9), in the order of arrival, so a long span delays an order after it by its own time, and the other way round.
  An order belongs to its user and to the read it was left for (`Scope`); named on another route it is unknown.
- A span without `until` ends when the work of its order begins, so nothing between the request and its work is left out, but at most 92 days after `since`.
  It is checked against the clock when its order is left and not again for a request that asks for that order: a span of almost 92 days would otherwise be refused while its client waits for it.
- An order answers the parameters it was left for; named with others it is unknown.
- **Every filter works the same way**: `subscription`, `session` and `task` are part of the order.
- **The clients** order the period `range` only; the running windows are answered within the request, as before.
- **Measured**: with 92 days of the use of production no request took over 47.5 ms and no statement over 77.1 ms ([M-PR3339](../hub-call-inventory/M-PR3339.md)).
- **A client from before this change** names no `order`, and its span is not made inside the request either: every request holds the bound, whatever the client's version (the owner's order of 2026-12-27).
  Its request leaves an order as well and is answered at once with `429 rate_limited` and `Retry-After: 1`; the same request again fetches the figures (`orders.repeated`).
  An answer without figures would break the contract such a client checks (`response_invalid`, as ADR-2721 accepted for the summary), and a `503` is not repeated by the agent tool.
  A `429` with `Retry-After` it has waited out by itself since 2026-12-09 (#783), up to 30 seconds, so its commands go on working and take about a second more.
  The figures of such an order are given once and are kept a minute at most, so a later request asks for its own time.
  A page opened before the change and an agent tool from before 2026-12-09 do not repeat by themselves: they show the refusal for a chosen span until they ask again.
- **Mixed versions, the other way round**: an older hub refuses the unknown parameter, and both clients ask once more without it.

## Consequences

- The hub sees which subscription served how many tokens of which person in which five minutes – metadata of the same
  kind as the charges per person (04-crypto §7).
  It already saw the tokens per session, the person and which
  organizations may use a subscription.
- A runner without this release sends no `subscription_id`: its sessions are missing from the overview, nothing is
  wrong.
  Roll-out: hub first (it announces `subscriptions.api: 2`), then runners.
- Use before the roll-out is not attributed retroactively.
- The share of the quota stays an estimate; a better split needs per-person measurements the provider does not offer.

## Alternatives considered

- Per-person quota readings: the provider has none.
- Joining `hub.usage_counter` with the session's access at read time: a session may move between subscriptions
  (renewal, exhaustion, ADR-081), and the counter has no time; the share of a window could not be computed.
- Hourly slots: the 5-hour window starts at any minute; five minutes keeps the error small at low cost.

## Deviation from DESIGN.md

None.
