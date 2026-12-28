# ADR-1164: AI value overview - the token consumption as subscription value and as API value

Status: Proposed (2026-12-14); extends [ADR-1010](1010-cost-monitoring.md) (cost monitoring); amended 2026-12-27 (section 3a: the subscriptions of both agent programs)

- [KONZEPT](../KONZEPT.md): [E-58](../KONZEPT.md#e-58), [E-66](../KONZEPT.md#e-66), [E-70](../KONZEPT.md#e-70), [E-50](../KONZEPT.md#e-50)
- Deviates from DESIGN.md: no
- Summary: The cost monitoring of an organization gets a second answer, the AI value overview: the tokens of a period valued twice, as the API value (the list-price value the platform already records per hour) and as the subscription value (what the organization's subscriptions cost in the period, spread over every token of the period).
  Nothing is charged; both are comparison values.
  The hub computes every figure once (`GET /v1/orgs/{org}/costs/value`), the web client and the agent tool show it; the monthly price per subscription tier and the tier of each subscription are settings of the organization that an organization admin writes (`PUT /v1/orgs/{org}/costs/value/settings`), kept with their history.
  The function is behind its own feature switch `ai_value`.

(Numbered after its pull request, `adr/README.md`.)

## Context

The cost monitoring of ADR-1010 shows the real costs (charges) and the computed costs (market-price equivalent) of an organization.
It answers "what would the tokens cost at list prices", but not "what do they cost us on the subscriptions we pay for".
An organization that runs its sessions mostly on flat-fee subscriptions wants both numbers side by side: the value of its consumption at API list prices, and the share of its subscription fees each task, person, model and day used.

Four facts of the stored data decide the design:

1. The tokens of every session are recorded per UTC hour with their list-price value in `hub.cost_hour` (source `tokens`, `quantity`, `value_micro_usd`, ADR-1010 section 4), at the time of the request, for every access kind.
   Before `recorded_since` the hours are an even spread of each session's totals.
2. The value of a token row is the `cost_micro_usd` of its `usage` items: the provider's reported cost (`provider`), else the model catalog's list price (`list_price`), or the same list price as a subscription equivalent (`subscription_equivalent`, `agent_runner.model.usage`).
   It holds no work-VM compute: that is a separate source of `cost_hour`.
3. A subscription is a `claude_subscription` or an `openai_subscription` record (`hub.credential`, ADR-090; section 3a) with `created_at`; its plan is sealed inside the record's ciphertext (for example `subscription_type` and `rate_limit_tier` of `contracts/credentials/claude_subscription.json`), so the hub cannot read it.
   The plaintext the hub holds of a subscription:
   - its owner and `created_at` (`hub.credential`), whose `is_primary` says nothing of a subscription any more;
   - whether it serves its owner's own sessions (`hub.subscription_own_use`);
   - the organizations and the pool its use names (`hub.subscription_use.orgs`, `pool`, `set_at`);
   - the tokens it served per five-minute slot, person, organization and session (`hub.subscription_usage`);
   - its account reference (`hub.subscription_account`) and its readings (`hub.subscription_sample`, `hub.subscription_quota`).
4. A removed subscription record is deleted from `hub.credential` with its child rows (`ON DELETE CASCADE`); the triggers of `20261210092540_row_history` copy them into `hub.row_history`, which no API and no reader reads.
   The hub therefore holds no readable end of a subscription.

## Decision

### 1. Two values of the same tokens

- View: **API value** (`api`)
  - What it is: the sum of `value_micro_usd` of the span's `cost_hour` token rows of the organization, exactly the computed token costs of ADR-1010 (`totals.computed.tokens_micro_usd` of `GET /v1/orgs/{org}/costs`)
  - Excludes: every work-VM resource (`vcpu`, `memory`, `disk`, `mac`, `egress`) and the held time
- View: **Subscription value** (`subscription`)
  - What it is: the subscription cost of the span, spread over the span's tokens at one price per token
  - Excludes: nothing is charged; the real charges of ADR-1010 are not part of either view

The two views value the same tokens and are never added.
The client's view switch only chooses which of the hub's figures it shows.

### 2. The formulas

All money is integer micro-USD; a token is input + output + cache read + cache write (the `quantity` of a token row).

- `tokens` = sum of `quantity` of the organization's token rows whose hour starts in the span.
- `api_value` = sum of `value_micro_usd` of the same rows.
- `api_per_million` = `api_value * 10^6 / tokens`, rounded half-even to a micro-USD; null when `tokens` is 0.
- For each counted subscription `s` (section 3) with tier `t(s)`: `active_ms(s)` = the length of `[max(from, s.created_at), min(to, at))`, 0 when empty.
- `cost(s)` = sum over the parts of `active_ms(s)` in which a monthly price `p` of `t(s)` is in force of `p * part_ms / (30 * 86 400 000)`, rounded once per subscription, half-even.
- `subscription_cost` = sum of `cost(s)` over the subscriptions that have a tier with a price in force at some time of their active time (the priced subscriptions).
- `subscription_per_million` = `subscription_cost * 10^6 / tokens`, rounded half-even; null when `tokens` is 0.
- The subscription value of a part `x` of the span (a task, a person, a model, a bucket) = `tokens(x) * subscription_cost / tokens`, rounded half-even per part; with `tokens` 0 every part is 0.
  The value of the whole span is `subscription_cost` itself whenever `tokens` is above 0.
- `factor` = `api_value / subscription_cost`, a number; null when `subscription_cost` or `tokens` is 0.
  It is the same ratio as `api_per_million / subscription_per_million`, computed from the exact totals rather than from the rounded prices.
- `factor_reason` names why `factor` is null (null when it is a number), the first that applies in this order: `no_subscriptions` (no counted subscription), `no_priced_subscription` (none has a tier with a price in force in its active time), `subscription_cost_zero` (the priced ones cost 0: a price of 0, or an active time too short for one micro-USD), `no_tokens` (the span has no tokens).

The parts are rounded each on its own, so a list of parts may differ from the total by up to half a micro-USD per part; the answer names this (`rounding_per_part`).

### 3. The subscription records

**Which subscriptions an organization counts.**
A live subscription record of either kind (section 3a) counts for organization `o` in the span when

- `o` owns it (`owner_kind` `org`, ADR-1892 and ADR-1882), or
- the one rule of the shared subscriptions releases it for `o` now (`agent_hub.subscriptions.shared.released_in`, ADR-788 section 1), or
- it served a session of `o` in the span (a `subscription_usage` row with `org_id` `o` and a slot in the span).

The rule is the one the list of shared subscriptions, the placement and the model picker use; the overview adds only the ownership to it.
It releases a record for `o` when its use mirror names `o` (`subscription_use.orgs` holds `o`) and its owner is an active member of `o` (`OWNER_IN_ORG`).
It also releases a record that its use mirror puts into the operator's pool (`subscription_use.pool`) while its owner holds the platform role `operator` and the verified platform log grants `o` the operator's subscriptions (ADR-079).
The use mirror is written by the owner's client and may name any organization; a mirror that names `o` while its owner is no active member of `o` (never was, or left) therefore adds nothing, and such a record counts only for the spans in which it served a session of `o`.
A member's own record counts by its use like every other one, also when it serves the member's own sessions.
A record the rule does not release for `o`, a pool record included, counts only for the spans in which it served a session of `o`.
The token files of platform devices, no subscriptions since 2026-12-27 (ADR-538 section 5a), were no records and are not counted for the time before either (`pool_token_files_not_counted`).

**The active time.**
A counted subscription is active from its record's `created_at`, or the start of the span when it is older, to the end of the span, or the hub's clock when the span reaches into the future.
The hub has no readable end (Context, fact 4): a record that still exists is taken as active until the end of the span, and a removed record is not counted at all, since its rows are no longer readable (`removed_subscriptions_not_counted`).
A subscription that also served other organizations, or its owner's other work, counts with its whole cost in every organization that counts it (`shared_subscription_full_cost`).

**The tier.**
The hub cannot read a subscription's plan (Context, fact 3), so the tier of a subscription is a setting of the organization: an organization admin assigns each counted subscription to a tier (section 4).
The newest assignment applies to the whole span (`tier_assigned_by_admin`).
A counted subscription without a tier is listed as "without a tier", left out of the subscription cost and named (`subscriptions_without_tier`, `unassigned`).

The tiers are a closed list of the subscription plans a session can run on: `pro`, `max_5x`, `max_20x`, `team_standard`, `team_premium`, `enterprise` of the one provider and the eight plans of the other one (section 3a).
The clients translate the keys; the hub sends no plan name.

### 3a. The subscriptions of both agent programs (amendment of 2026-12-27)

The owner ordered on 2026-12-27 that an `openai_subscription` record and a `claude_subscription` record are treated the same in every part of the platform.
Until then this overview counted `claude_subscription` records only.

- **One list of the counted kinds.**
  `agent_hub.costs.value.PLANS` names each counted kind with the plans of its provider; every statement and rule of the overview and its settings takes the kinds from there, and a registry of the subscription kinds replaces it when there is one.
- **The plans of the second provider.**
  `openai_plus`, `openai_pro_100`, `openai_pro_200`, `openai_pro_500`, `openai_business_standard`, `openai_business_premium`, `openai_enterprise` and `openai_edu`, after the six tiers in the order of the list.
  They carry the prefix `openai_`, because `pro` and `enterprise` are taken; the six keep their names, so every stored price and assignment keeps its meaning.
  They are the plans the provider's price page (`https://chatgpt.com/pricing/`) and its page of the program's prices (`https://learn.chatgpt.com/docs/pricing`) named on 2026-12-27; its plans Free and Go are left out, because the program's sessions do not run on them.
  No price is preset for either provider: an admin enters them.
- **A plan belongs to one provider.**
  An assignment takes a plan of the record's provider or none; a plan of the other provider is `400 request_invalid` with the pointer `/assignments/<i>/tier`, for either kind.
  `offered_tiers` of each entry of `subscriptions` lists the plans of its record's provider, so a client offers only what the hub takes.
- **What the organization owns.**
  A record of an organization counts by its ownership, for either kind, with `counted_by` `use`, also while its use mirror names nobody.
  Its `owner_id` is the organization's own ID, and both clients name the organization as the owner.
- **What the rule releases.**
  The rule of the shared subscriptions (`released_in`) covers both kinds since the amendment of ADR-1882 of 2026-12-27 (PR-3378), and the overview asks it for every kind of `PLANS`.
  So an `openai_subscription` record of a person that names the organization, and one in the operator's pool, count like a `claude_subscription` record.
- **The schema.**
  Hub migration `20261227164258_ai_value_second_program_tiers` widens the CHECK of `tier` (text) in both settings tables; it changes no row, and older hub code runs on it unchanged.
- **Mixed versions.**
  A web page loaded before the change leaves out rows with a new tier until it is reloaded, while the sums stay the hub's; an older agent tool prints the tiers as they come; an older hub refuses a new tier with `400 request_invalid` and sends no `offered_tiers`, for which the web client offers the first six.
  Its overview never carries a new tier, but its settings answers return a stored assignment to one, because it reads every stored assignment; they leave out the prices of the new tiers.

### 4. The settings of the organization

Two append-only tables of hub migration `20261214135959_ai_value_settings`; both refuse every update and delete (`hub.refuse_change()`, E-66), the writer may select and insert, as `hub.market_price` keeps every price with its `valid_from`:

- `hub.subscription_tier_price`: primary key (`org_id`, `tier`, `valid_from`), `monthly_price_micro_usd` (bigint, null: no price from then on, 0 to 10^12 otherwise), `set_by` (the admin's user ID).
  `valid_from` is the hub's clock of the write, or one microsecond after the tier's newest row when the clock has not passed it, so the key stays unique without a sequence.
  The price of a tier at a time is the row of that tier with the latest `valid_from` at or before it; before the first row of a tier, its first row applies (`price_before_first_set`), so a tier's first price, entered today, also values the past days of a period.
  A later change applies from its `valid_from` on: the earlier days keep the price that was in force then, and a price cleared (null) inside the span still values the time before it.
- `hub.subscription_tier_assignment`: primary key (`org_id`, `credential_id`, `set_at`), `tier` (the closed list, null: no tier), `set_by`; no foreign key, so the assignment outlives its record; `set_at` as `valid_from` above.
  The tier of a subscription is its newest row.

The same migration adds the index (`org_id`, `slot`, `credential_id`) on `hub.subscription_usage`; hub migration `20261215104012_subscription_usage_org_credential` replaces it by the index `subscription_usage_org_credential` (`org_id`, `credential_id`, `slot`).
`hub.subscription_usage` is a record table of five-minute slots that only grows, so neither the read nor the write reads its rows.
The read skips from one subscription that ever served the organization to the next on that index and probes each for a slot in the span.
The write's check probes once each named subscription the rule does not release (`min(slot)`, so no estimate of the planner turns a probe into a sequential scan).
Their time grows with the subscriptions that served the organization, not with their usage rows.

`GET /v1/orgs/{org}/costs/value/settings` (`org:admin`, read-logged `read.org.costs.value.settings`) answers the stored settings.
It is a read (03-api.md section 1): anyone but an active member of the organization, an unknown or a malformed organization `404 not_found` alike, an active member who is no admin `403 forbidden` (`agent_hub.orgs.rights.require` with `org:member`, then with `org:admin` and `write`).
It answers the newest row of every tier that has a price row (`prices`) and the newest row of every subscription that has an assignment row (`assignments`, each with `owner_id` as in section 5).

`PUT /v1/orgs/{org}/costs/value/settings` (`org:admin`) takes `prices` (per tier a monthly price or null) and `assignments` (per subscription a tier or null, at most 500 in one write), at least one entry, each tier and each subscription at most once.
It reads the newest row of every named tier and subscription and inserts every changed row in one statement per table, so the number of statements does not grow with the entries (ADR-1191 section 4).
An assignment names a subscription the organization counts in some span: a live record of either kind that the organization owns, that the rule of section 3 releases for it at the time of the write, or that served one of its sessions (`subscription_usage`); another ID is `400 request_invalid` with the pointer of the entry.
A record whose use mirror names the organization while its owner is no active member of it is such another ID unless it served one of its sessions.
A write that changes nothing (the same price or tier as the newest row) adds no row.
The form of the body is checked first (`400 request_invalid`); then the write rule of 03-api.md section 1: a caller who is no admin of a known organization (a member or not) gets `403 forbidden`, an unknown or malformed organization `404 not_found` (`agent_hub.orgs.rights.require` with `write`), as `PUT /v1/orgs/{org}/task-handling`; the feature switched off answers like an unknown path.
It answers the settings as they are after the write and is audited as `org.ai_value_settings` (the number of price and assignment rows written and the tiers whose price changed, no amount).

### 5. The answer

`GET /v1/orgs/{org}/costs/value`, right `org:member`, read-logged (`read.org.costs.value`), only while the feature `ai_value` is on; contract `contracts/api/org-costs-value.response.json`, change note `contracts/changes/AI-VALUE.md`.
Every figure, share and order is the hub's, computed in SQL and in the hub from one snapshot (`REPEATABLE READ`); the clients compute nothing (CONTRIBUTING "The frontend shows what the database holds").

It reuses the rules of ADR-1010 section 5 unchanged: the span and its parameters (`period`, `from`, `to`, `bucket`, `tz`; `agent_hub.costs.periods`), the half-open span widened to its hour, the buckets, `recorded_since`, the responsible person of section 3, `readable` and the refusals.
Tokens are attributed to the hour they were requested, not to the task's creation day.

- **Both views at once:** `api` and `subscription` each carry the value and the price per million tokens, and every row of `series`, `tasks`, `people` and `models` carries both values; `factor` compares them, and `factor_reason` names why there is none (section 2).
  `api` also names the part of the value spread before `recorded_since` (`spread_micro_usd`) and the cost bases (`bases`); `subscription` also names `cost_micro_usd`, the number of counted subscriptions (`subscriptions`) and of priced ones (`priced_subscriptions`).
  `totals` holds what both share: `tokens`, `spread_tokens` (the tokens spread before `recorded_since`), `tasks` and `people`; the number of models is `models_count`, apart from `totals`.
- **A consumption:** a task, a person or a model counts when it has tokens above 0 or an API value above 0 in the span; held time or work-VM resources alone are none.
- **The orders are the hub's:** `tasks_sort` and `people_sort` (`api`, `subscription`, `tokens`; tasks also `number`, people also `tasks`), `models_sort` (`api`, `subscription`, `tokens`; the unknown model always last), each `<key>_desc|asc`, default `api_desc`, ties by tokens and API value (descending), then the ID.
  The subscription value is proportional to the tokens, so `subscription_*` and `tokens_*` give the same order; both exist so that a client sorts each view by its own key.
- **Caps are named:** as ADR-1010 (`limits` with `tasks`, `people`, `models` and `subscriptions`, `tasks_more`, `people_more`, `models_count`, `tasks_truncated`, `people_truncated`, `models_truncated`, `subscriptions_truncated`); the totals are never cut.
- **The subscription assumptions are shown:** `tiers` lists every tier with a counted subscription or a price in force in the span, in the order of the tier list.
  Per tier: the number of subscriptions (`subscriptions`), their active days (`active_days`), the monthly price in force at the end of the span (`monthly_price_micro_usd`) with its `price_valid_from` (both null: no price in force then).
  It also names how many other prices of the tier were in force in the span (`price_changes`), the cost (`cost_micro_usd`) and its share of `subscription_cost` (`share`).
  `unassigned` holds the number of counted subscriptions without a tier and their active days (`subscriptions`, `active_days`).
  A subscription with a tier but no price of it in force at any time of its active time is left out of the cost and named (`tiers_without_price`); a price cleared inside the span is no such case, since the price before it values the time it was in force, although the tier's price at the end of the span is null.
- **The subscriptions themselves** (`subscriptions`, most cost first, at most 1 000) go only to an organization admin, the one who assigns the tiers; every other member gets the tier sums only, and the field is absent, not empty.
  Each names `subscription_id`, `provider` (since 2026-12-27, [ADR-1882](1882-review-2-prefers-the-accepted-second-program-model.md)), `tier`, `created_at` of the record, `active_days`, `cost_micro_usd`, `counted_by`, `owner_id` and `pool`.
  `counted_by` is `use` when the organization owns the record (section 3a) or the rule of section 3 releases it, `served` when it served a session of the organization in the span, and `both` when it is counted for both reasons.
  The web client names the ownership as a reason of its own: where `owner_id` is the organization's ID it says that the subscription belongs to the organization, also when it served its sessions, and only for a released record that it is assigned.
  The ownership is named alone, whether or not a use of the record also names the organization: an owned record of either kind counts without a use, with an empty one and with one that names the organization, which changes no value of the answer.
  Such a use comes from the database for the second provider, and from the client or the login that seals it for a new or moved record of the first (ADR-1882).
  The two fields already tell the ownership and the assignment apart, so `counted_by` gets no further value, which an older client would not know.
  `owner_id` is the organization's ID when the organization itself holds the record (section 3a), and the record's owner while the owner is an active member of the organization.
  It is null whenever the owner is neither, and in the settings answers also for a record that no longer exists.
  Such an owner is for example an operator whose pool reaches the organization, or the owner of a record that served its sessions and who never was a member or left (also an operator whose pool no longer reaches it).
  `pool` is whether the operator's pool reaches the organization through it under the rule of section 3.
  A record counted because its use mirror names the organization always has its `owner_id`: the rule of section 3 counts it only while its owner is an active member.
  `pool` is the fact `use.pool` of the list of shared subscriptions shows (ADR-788); `owner_id` follows the membership alone and so goes one step further than that list.
  A pool record of an operator who is an active member carries both its `owner_id` and `pool: true` here, while the list names no owner for a record that only the pool makes usable (`owner_shown()`, ADR-754); the admin reads that member's name in the organization's member list anyway.
  The hub sends no name, no account and not whether a record serves its owner's own sessions.
- **The remaining assumptions** are a sorted list of codes the clients translate (`assumptions`); the always-present ones describe the method, the conditional ones appear only when they apply to the span:
  - always: `month_is_30_days`, `api_value_excludes_compute`, `subscription_value_spread_by_tokens`, `all_tokens_denominator`, `tier_assigned_by_admin`, `active_until_span_end`, `removed_subscriptions_not_counted`, `shared_subscription_full_cost`, `pool_token_files_not_counted`, `rounding_per_part`, `view_only_not_counted`;
  - `view_only_not_counted` names that a subscription only to look at (not released for the organization by the rule of section 3, never serving one of its sessions in the span) is not counted;
  - when they apply: `no_tokens`, `no_subscriptions`, `tiers_without_price`, `subscriptions_without_tier`, `price_before_first_set`, `spread_before_recorded_since`, `api_value_provider_cost` (some token value is the provider's reported cost instead of a list price).
- `api.bases` names the cost bases of the span's token values (`provider`, `list_price`, `subscription_equivalent`) as `rates.token_bases` of ADR-1010 does.

**Who sees what.**
Every active member sees every figure of the organization, as ADR-1010 section 5; a task of a workgroup the caller does not read is listed with `readable: false`.
The hub sends user and subscription IDs, never names; both clients name people from the member list.
Both clients title a subscription by the e-mail address of its account, by its ID while the address does not open for the reader ([ADR-1892](1892-subscriptions-owned-by-an-organization.md) section 6e).
The web client names its owner below, a member of the member list or the organization itself (`owner_id`), "Operator pool" (`pool`) or "No active member of the organization".
The agent tool prints each subscription with its `title` and its owner's name (`owner_name`: the member's or the organization's, null without an owner).
The monthly prices per tier are shown to every member: they are the assumptions the subscription value rests on.

### 6. The feature switch

`ai_value` in `src/agent_hub/features.json` (ADR-906 section 11), one line per environment.
While it is off the hub is built without its three routes (their paths answer like unknown paths), the web client leaves the AI value routes out of its router and hides their entry, and the agent tool's command asks `GET /v1/config` first and ends as `hub_refused` with `reason` `ai_value_off`.
`GET /v1/config` publishes it as the optional `features.ai_value`.
The route reads the tables of the cost monitoring but does not depend on the switch `cost_monitoring`, so either can be switched alone.
The settings tables are not behind the switch in the database (the migration always runs); only the routes are.

### 7. Web and agent tool

- Web: the page "AI value" (`/o/:org/costs/value`, calm pages E-70) with a navigation entry of its own right after "Costs", shown also while `cost_monitoring` is off, and the view switch "Subscription value" / "API value" (the subscription value first, the default).
  The overview shows the headline figures of the chosen view, the comparison of both prices per million tokens, the factor or the hub's reason, the top people and tasks, and on request the models and the course per bucket; the full lists of tasks, people and models are sub-pages of their own.
  The sub-page of the assumptions shows the tiers with their prices and active days and the assumptions as translated sentences, and offers an admin the editor of the prices per tier.
  The sub-page of the counted subscriptions lists them for an admin, who chooses the tier of each there.
  Its API value headline and its API value per model show the computed token costs of the cost monitoring once more: a kept overlap, recorded with the owner's order of 2026-12-14 as its reason in [ADR-642](642-every-view-in-one-place.md) §6; while `cost_monitoring` is on, the pages link to the cost pages.
- Agent tool: `agent-platform costs value --org <org> [period options of costs overview] [--all-tasks] [--all-people] [--tasks-sort] [--people-sort] [--models-sort]` prints the hub's answer with only what a reader needs beside it (`labels`, `headline`, the member names, the `title` and `owner_name` of a subscription).
  `agent-platform costs value-settings --org <org>` without options reads the stored settings, and with `[--price <tier>=<usd>|none]... [--tier <subscription>=<tier>|none]...` writes them.

## Consequences

- One more read over `cost_hour` (the same index `(org_id, hour)`, in six statements of one snapshot) plus the subscription tables, bounded by the span of at most 92 days.
  Since the migration `20261226115850_cost_day` the whole UTC days of the span come from the sums the hub keeps ([ADR-1010](1010-cost-monitoring.md) section 4a), in one statement; the times below are those of the read before it.
- The responsible person of each task with tokens is computed once per task (a subquery the planner does not flatten (OFFSET 0), `agent_hub.costs.attribution.responsible`), not once per token row, which also keeps each statement below the planner's JIT threshold.
  Its lookup of a task's first `task.meta` has an index of its own (hub migration `20261214162345_event_task_meta_scope`: `hub.event (task_id, scope_id, scope_seq) WHERE kind = 'task.meta'`); without it the planner could combine two indexes and read every event of the workgroup per task (3.5 s instead of 36 ms for the read on the volume data set).
  Those two times were measured on a head no later than commit `d44dfe10` of this pull request.
- The time of the three routes as ADR-1191 section 2 measures it was taken with the code of commit `93af0ba3` on the volume data set of `scripts/hub_test_volume.py`, after `VACUUM ANALYZE`, in a work VM with 4 CPUs.
  The data set holds 1 200 tasks with 3 600 token hours, 183 412 events and 133 590 audit rows, 400 shared subscriptions counted by their use and five counted only because they served (a member's own record among them).
  It holds 1 271 808 rows of `hub.subscription_usage` (`Seeder.value_usage`): 1 059 840 of the volume org, 40 sessions in every five-minute slot of the last 92 days, and 211 968 of another organization.
  The measuring copy adds 100 further counted subscriptions, so that the largest settings body names 500.
  The hub records no such time itself (only `Server-Timing`, which ends at the start of the response), so the measured hub process carried an outermost ASGI layer for the measurement only: from uvicorn's call of the application after the request line and the headers to the return of the `send` of the last body message.
  Each read case got 300 signed requests in a row and each write case 200 that alternate two values, so that every request writes every entry, each case after five requests that are not counted.
  Beside them ran a probe of pure CPU work every 10 ms and a probe that writes 4 KiB with `fsync` to the database's disk every 20 ms, and the hub process logged every full garbage collection; the hub, PostgreSQL, the probes and the client ran without `nice`.
  A request above 100 ms counts as in a stall of the VM when the CPU probe took more than 10 ms or the `fsync` probe more than 20 ms during it.
- With the settings as seeded (8 price rows, 12 tier assignment rows), minimum, median, 90th and 99th percentile and maximum in ms: the read without parameters 17.8, 23.7, 29.3, 60.9 and 78.1; `period=30d` 34.1, 42.9, 47.4, 85.4 and 99.8; `period=30d&people=all` 34.8, 40.8, 47.0, 97.1 and 128.5.
  `period=7d&bucket=hour` took 25.2, 32.2, 34.9, 72.6 and 84.7; a range of 92 days 31.3, 41.6, 47.2, 83.9 and 102.5; `period=30d&tasks=all` 38.9, 47.1, 53.9, 92.5 and 113.4.
  The settings read took 5.1, 8.5, 10.3, 15.3 and 76.1; the settings write with one price and one assignment 15.2, 19.8, 22.0, 30.5 and 75.1, with six prices and 100 assignments 18.1, 22.0, 26.9, 43.2 and 60.6, with six prices and 500 assignments 24.3, 30.2, 43.2, 98.5 and 136.2.
  Seven requests were above 100 ms: four in a stall of the VM's disk (the `fsync` probe took 68.7 to 110.2 ms; `people=all` 114.0 and 128.5, the 92 days 102.5, the largest write 136.2) and three in a full collection of 57 to 73 ms (`tasks=all` 113.4, `people=all` 109.2, the largest write 120.2).
- The same code after the writes of that measurement and of an earlier one, with about 2 670 price rows and 122 900 tier assignment rows: the read without parameters 27.7, 32.6, 45.5, 133.7 and 141.2; `period=30d` 44.5, 52.9, 60.1, 101.2 and 159.4.
  `period=30d&tasks=all` took 50.2, 57.6, 61.3, 108.8 and 136.8; `period=30d&people=all` 42.1, 51.3, 56.8, 94.1 and 116.0; `period=7d&bucket=hour` 32.7, 36.9, 40.3, 52.5 and 86.3; the 92 days 39.0, 45.6, 52.7, 90.7 and 103.0.
  The settings read took 11.0, 16.0, 18.6, 26.7 and 59.3; the writes 18.1, 25.2, 28.2, 63.6 and 68.8 (one price, one assignment), 19.3, 26.6, 30.2, 66.0 and 78.0 (six prices, 100 assignments) and 25.4, 31.7, 35.5, 73.1 and 85.9 (six prices, 500 assignments).
  23 requests were above 100 ms: twelve in a stall of the VM's disk (the `fsync` probe took 41.6 to 144.6 ms; eight of the read without parameters within three seconds), and ten in a full collection of 39 to 70 ms (one of them also in a disk stall).
  The last one, of `tasks=all` (108.8 ms against a median of 57.6), had the CPU probe at 2.5 to 3.6 ms against its median of 0.59 ms and the `fsync` probe at 4 to 8 ms against 1.1 ms: the VM was slowed throughout it, below the bounds of a stall.
  Measured once more with about 5 320 price rows and 245 700 tier assignment rows, the read without parameters took 26.7, 32.9, 37.2, 78.0 and 133.2, `tasks=all` 50.0, 61.3, 67.2, 110.6 and 131.5, the 92 days 43.6, 52.0, 56.0, 87.9 and 106.2 and the settings read 12.9, 16.9, 18.7, 26.2 and 65.9.
  Of its eleven requests above 100 ms ten fell into a full collection and one into a stall of the disk.
  A first run of every case with the code before `93af0ba3`, the settings as seeded and the probes at medians of 0.46 ms (CPU) and 0.81 ms (`fsync`) instead of 0.58 and 1.01 ms had medians 3 to 17 ms lower and two requests above 100 ms, one in a full collection and one in a stall of the disk.
- `EXPLAIN (ANALYZE, BUFFERS)` of every statement of `agent_hub.costs.value` on that data set ran for the spans of today, seven days with hour buckets, 30 days and 92 days (the writes rolled back).
  Every read of `hub.subscription_usage` is an index-only scan of `subscription_usage_org_credential`, at most two probes per subscription that ever served the organization (here five), whatever the span; the statement of the counted subscriptions took 4.3 to 7.6 ms, the check of 500 named subscriptions 0.15 ms.
  The token statements read the span's hours through `cost_hour_org_hour`, or the whole of `hub.cost_hour` when the span holds all its 3 600 rows, at most 7.2 ms each for 92 days; the settings tables are read through their primary keys once they hold more than a few dozen rows.
  The prices of the organization are read whole, as segments of time (`_SEGMENTS`, `_TIER_PRICES`): 2.0 to 2.5 ms for the 2 666 price rows the alternating writes leave.
  This measurement found two defects, both fixed in this pull request.
  The check of the write probed with `LIMIT 1`, and the planner's estimate answered it with a sequential scan that read the whole usage table for every named subscription without a row (23 s for 500); it now asks for `min(slot)` (`_FIRST_SLOT`).
  The statement of the counted subscriptions joined every subscription to every price of its tier (195 ms with 505 subscriptions and 2 666 price rows); it now sums the prices once per tier and start of the active time.
  The read and a settings write that names an assignment verify the platform log through `_released` (`platform_state` on `develop`, cached per hub process at the log's head), as 28 other calls of `platform_state` in `src/agent_hub` do, `GET /v1/me/subscriptions` among them.
  Measured with the code of commit `3d005a72`, the first request after the hub started took 160 and 169 ms for the read without parameters and 135 and 132 ms for `GET /v1/me/subscriptions`, against 40 to 47 and 21 to 28 ms right after; the first request after a new platform log entry took 159 and 151 ms and 124 and 131 ms.
  The figures above are taken with that cache filled.
- The write reads the newest row of every named tier and subscription and inserts the changed rows in one statement per table, and it takes at most 500 assignments (since commit `2afa4cf7`).
  Before, it ran two statements per entry; the first review measured 33 to 35 ms for 10, 83 to 87 ms for 100 and 538 to 639 ms for 1 000 assignments.
  With the cap still at 1 000 the code of `2afa4cf7` took 38.6, 49.1, 70.6, 155.3 and 249.9 ms for the largest body, eight requests above 100 ms, five of them in nothing but a full collection, because the median and a collection of 45 to 60 ms together pass 100 ms; so the cap is 500.
  The statements that find the newest rows are never prepared statements (`agent_hub.costs.value.NO_GENERIC_PLAN`): with a generic plan cached while the tables were nearly empty, the write of 100 assignments grew from 46 to 139 ms on average of 20 requests (single requests up to 394 ms) within 200 requests, while the table grew by 20 000 rows.
- The owner decided on 2026-12-15 about the two causes above that single requests of these routes share with every route of the hub, the full collection of the hub process and the first request after a hub start, which verifies the platform log.
  The decision in the owner's words: "Die zwei Ursachen (Speicherbereinigung, erste Anfrage nach Hub-Start) gelten als bestehende Verstösse von develop.
  #1164 darf gemergt werden; halte den Entscheid in ADR-1164 fest.
  Danach ist ein eigener Bugfix-PR für die zwei Ursachen erlaubt."
  In English: the two causes count as existing violations of `develop`, this change may be merged with them, and a bug-fix pull request of its own for the two causes is allowed after it.
  The decision covers these two causes and no other request above 100 ms; it adds no call to section 5 of [ADR-1191](1191-every-hub-api-call-answers-within-100-ms.md).
  Both causes are repaired by pull request #1300 ([ADR-1300](1300-no-cold-platform-log-check-and-no-long-full-collection-in-a-request.md)).
- The subscription value moves when a price or a tier changes: it is computed at read time from the settings, nothing is stored per task.
- A subscription removed today disappears from every earlier period, because its rows are no longer readable; the answer names this.
- Contract change AI-VALUE: three new routes, the feature `ai_value` in `features` of `GET /v1/config`, the read logs `read.org.costs.value` and `read.org.costs.value.settings`, the audit action `org.ai_value_settings` and the six view types `costs.value…` of the UI health report (`contracts/enums/ui-views.json`).

## Open points

Decisions of the owner; the hub, the page and the tool are built as described above until the owner decides.

1. The tier is assigned by an admin because the plan is sealed in the record.
   Alternative: the owner's client mirrors the plan in plaintext next to the use mirror (`subscription_use`), which weakens what is sealed today.
2. The end of a subscription is not readable (Context, fact 4).
   Alternative: record a plaintext end (`ended_at`) when a record is removed, so a removed subscription still counts for the time it was active.
3. A subscription that serves several organizations counts with its whole cost in each.
   Alternative: split its cost by each organization's share of the tokens it served in the span.
4. Every token of the span is valued at the one subscription price, also the tokens of an API key or of the platform's model access.
   Alternative: divide the subscription cost only by the tokens the subscriptions served (`subscription_usage`).

## Alternatives considered

- **A second, separate cost feature.**
  It would repeat the span, the buckets, the responsible person and the read rules of ADR-1010; rejected, the overview extends it.
- **Compute the subscription value in the client from the cost overview.**
  Forbidden by CONTRIBUTING ("The frontend shows what the database holds") and E-58.
- **Store the subscription value per task at recording time.**
  A price or a tier entered later would not reach the past; the value is cheap to compute at read time from `cost_hour`.
- **Take the price of a tier from a constant of the code.**
  Plans and prices change and differ per organization; the owner asked for a setting an admin edits.

## Deviation from DESIGN.md

None.
