# AI-VALUE – AI value overview of an organization

Additive contract changes (ADR-027 section 3) of [ADR-1164](../../docs/platform/adr/1164-ai-value-overview.md): three new routes behind the new feature switch `ai_value`, their read logs and audit action, six view types of the UI health report, and two new append-only tables of the organization's settings (hub migration `20261214135959_ai_value_settings`).
The hub migration `20261214162345_event_task_meta_scope` only adds an index.
The hub migration `20261215104012_subscription_usage_org_credential` only replaces an index of `hub.subscription_usage`: (`org_id`, `credential_id`, `slot`) instead of the (`org_id`, `slot`, `credential_id`) of `20261214135959_ai_value_settings`.

An older client ignores the new field of `GET /v1/config`.
An older hub sends no `ai_value`, which every client reads as "the AI value overview is off": the switch is the hub's (ADR-906 section 11), no client holds one of its own.

## The switch

- `api/config.response.json`: optional `features.ai_value` (boolean), from `src/agent_hub/features.json` (its line per environment is the switch's only place).
- Fixtures: `valid/features-ai-value.json`, `invalid/features-ai-value-not-boolean.json`.
- While it is off the three routes answer like unknown paths (`404 not_found`).

## The routes (03-api.md section 4.11b)

- `GET /v1/orgs/{org}/costs/value` (`org:member`, read log `read.org.costs.value`): `api/org-costs-value.request.json` (the period parameters of `GET /v1/orgs/{org}/costs`, `tasks=all`, `people=all`, `tasks_sort`, `people_sort`, `models_sort`) and `api/org-costs-value.response.json`.
- The answer carries both views at once: `api` and `subscription` (value, price per million tokens), `factor`, and per task, person, model and bucket both values; the client's view switch only chooses which it shows.
- The orders are the hub's (`<key>_desc|asc` with the keys `api`, `subscription`, `tokens`, for tasks also `number`, for people also `tasks`; default `api_desc`); fixtures `org-costs-value.request/valid/sorted.json`, `invalid/tasks-sort-computed.json`, `invalid/models-sort-by-number.json`.
- Caps are named as in COST-MON: `limits` (`tasks`, `people`, `models`, `subscriptions`), `tasks_more`, `people_more`, `models_count`, and the optional `tasks_truncated`, `people_truncated`, `models_truncated`, `subscriptions_truncated` (`true` only); fixture `org-costs-value.response/valid/truncated.json`.
- A subscription counts for the organization when the one rule of the shared subscriptions releases it for the organization (ADR-788 section 1), or when it served one of its sessions in the span (ADR-1164 section 3).
  `counted_by` `use` names the first, and the ownership (below).
  The rule releases a record whose use mirror names the organization while its owner is an active member of it, or one the operator's pool reaches it through.
  A member's own record counts by its use as well, also when it serves the member's own sessions.
- `subscriptions` (each counted subscription with its tier and cost) is optional: the hub sends it only to an `org:admin`, who assigns the tiers, and leaves it out for every other member (fixture `valid/member-without-subscriptions.json`).
- Each entry of `subscriptions` names `owner_id` (the organization's ID when it holds the record itself, the record's owner while an active member of the organization, else null) and `pool` (the operator's pool reaches the organization through the record under the one rule); fixtures `invalid/subscription-without-owner.json`, `invalid/subscription-with-owner-name.json`.
- `tiers`, `unassigned` and `assumptions` name the subscription assumptions and every remaining assumption as codes (closed list in the schema, among them `view_only_not_counted`), which the clients translate.
- Both prices per million tokens (`api.per_million_micro_usd`, `subscription.per_million_micro_usd`) are null only when the span has no tokens; `factor` is null when the span has no tokens or no subscription cost (fixture `valid/no-tokens.json`).
- `factor_reason` (required) is null when `factor` is a number, else why it is null.
  The first that applies in this order (closed list): `no_subscriptions` (no subscription counted in the span), `no_priced_subscription` (none has a tier with a price in force in its active time), `subscription_cost_zero` (the priced ones cost 0), `no_tokens` (the span has no tokens).
  The schema holds the closed list; that a code comes exactly when `factor` is null is the hub's rule, tested in `tests/platform/hub/costs/test_value_read.py` (the contract's keywords cannot tie two fields, `tests/platform/contracts/harness.py`).
  Fixtures `valid/no-priced-subscription.json`, `valid/subscription-cost-zero.json`, `valid/no-tokens-with-cost.json`, `invalid/factor-reason-unknown.json`, `invalid/without-factor-reason.json`.
- The assumption `tiers_without_price` appears when a counted subscription has a tier but no price of it in force at any time of its active time; a price cleared inside the span still values the time before it, and the tier's `monthly_price_micro_usd` (the price at the end of the span) is then null.
- `GET /v1/orgs/{org}/costs/value/settings` (`org:admin`, read log `read.org.costs.value.settings`): `api/org-costs-value-settings.request.json` (no parameter) and `api/org-costs-value-settings.response.json` (the stored settings: the answer of the write without `written`; fixtures `valid/basic.json`, `valid/empty.json`, `invalid/with-written.json`).
- `PUT /v1/orgs/{org}/costs/value/settings` (`org:admin`, audit `org.ai_value_settings`): `api/org-costs-value-settings-put.request.json` (`prices` per tier and `assignments` per subscription, at least one entry, at most 500 assignments) and `api/org-costs-value-settings-put.response.json` (the settings after the write and the rows it added).
- The largest body, every tier and 500 assignments, is fixture `org-costs-value-settings-put.request/valid/at-the-cap.json`; one assignment more is `invalid/assignments-above-the-cap.json`.
- Each assignment of both settings answers names `owner_id` as `subscriptions` does, null also for a record that no longer exists (fixtures `org-costs-value-settings-put.response/valid/record-gone.json`, `invalid/assignment-without-owner.json`).
- Errors are existing codes: `400 request_invalid` with the pointer of the parameter or entry (also a subscription the organization does not count, or a tier or subscription named twice), `404 not_found` on both reads for a caller who is no active member, an unknown or a malformed organization.
- A record whose use mirror names the organization while its owner is no active member of it, and that never served one of its sessions, is such a subscription: its assignment is `400 request_invalid`.
- The settings read follows the read rule of 03-api.md section 1: anyone but an active member, an unknown or a malformed organization `404 not_found`; an active member who is no admin `403 forbidden` (`agent_hub.orgs.rights.require` with `org:member`, then with `org:admin` and `write`).
- The settings write follows the write rule: a caller who is no admin of a known organization `403 forbidden` (`agent_hub.orgs.rights.require` with `write`, as `PUT /v1/orgs/{org}/task-handling`), an unknown or malformed one `404 not_found`.
- Audit: `read.org.costs.value` and `read.org.costs.value.settings` (empty detail, `audit/read.org.costs.value.json`, `audit/read.org.costs.value.settings.json`), `org.ai_value_settings` (the number of rows written and the tiers whose price changed, `audit/org.ai_value_settings.json`).

## Both programs (amendment of 2026-12-27)

The overview counts the records of both kinds, `claude_subscription` and `openai_subscription`, and offers the plans of both providers (ADR-1164 section 3).
The hub migration `20261227164258_ai_value_second_program_tiers` only widens the two CHECKs of the tiers; every stored price and assignment keeps its value and its meaning.

- `api/org-costs-value.response.json`: `$defs/tier` has eight more values: `openai_plus`, `openai_pro_100`, `openai_pro_200`, `openai_pro_500`, `openai_business_standard`, `openai_business_premium`, `openai_enterprise` and `openai_edu`.
  `tiers` and the `prices` of the settings answers and of the write hold at most 14 entries instead of 6.
- `api/org-costs-value.response.json`: each entry of `subscriptions` names `offered_tiers` (optional), the plans of the record's provider, the only tiers an assignment of it takes.
- A record the organization owns counts for it by the ownership, for either kind, with `counted_by` `use`.
  Its `owner_id` is the organization's own ID, in `subscriptions` and in both settings answers; the clients compare it with `org_id` and name the organization as the owner.
  The hub sent this ID before the change already, and the schema allowed it; only its description did not say so.
- `PUT /v1/orgs/{org}/costs/value/settings` refuses a plan of the other provider with `400 request_invalid` and the pointer `/assignments/<i>/tier`, for either kind; `null` is always taken.
- `audit/org.ai_value_settings.json`: `tiers` takes the 14 names.
- Fixtures: `both-programs.json` of the answer, of both settings answers and of the write, `org-costs-value.response/invalid/offered-tier-unknown.json`, `audit/org.ai_value_settings/valid/every-tier.json`.

Mixed versions:

- A web page loaded before the change leaves out the rows whose tier it does not know until it is reloaded; the sums are the hub's and stay right.
  It offers the first six tiers for every record, and the hub refuses one of them for a record of the second program.
  It names the owner of a record the organization holds as a member whose name is not known yet; the row, its figures and its tier stay usable.
- An agent tool from before the change prints and sends the tier names as they come; it holds no list of its own.
  It prints `owner_name` null for a record the organization holds.
- A hub from before the change sends no `offered_tiers` and counts records of the first kind only, so a client then offers the first six tiers; it refuses a new tier with `400 request_invalid`.
  The rows of its overview (`tiers`, `subscriptions`) never carry a new tier.
  Once a newer hub has stored an assignment to a new tier, both settings answers of the older hub (`GET` and `PUT`) return it with that tier, because they read every stored assignment.
  They leave out the prices of the new tiers, because they ask for the prices of the first six only; the stored prices stay and come back with the newer hub.
  A web page from before the change leaves out such an assignment; a newer one and every agent tool take it as it comes.

## The view types (UI health report)

- `enums/ui-views.json` and its copy `src/agent_hub/telemetry/views.py`: `costs.value`, `costs.value-tasks`, `costs.value-people`, `costs.value-models`, `costs.value-assumptions`, `costs.value-subscriptions`, after `costs.person-models`, for the routes `/o/:org/costs/value`, `…/tasks`, `…/people`, `…/models`, `…/assumptions`, `…/subscriptions`.
