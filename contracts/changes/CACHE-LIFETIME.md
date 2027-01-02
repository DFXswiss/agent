# CACHE-LIFETIME: the prompt cache is measured per model request

Additive contract changes (ADR-027 section 3) of pull request #5789.
A model provider keeps a prompt cache entry for the lifetime the request asks for, five minutes or one hour, and charges a write of the longer one more.
Which lifetime costs less depends on how often a session pauses for how long, and on whether a change of the subscription loses the cache.
The platform kept only sums per session and five-minute slot, so it could not answer that.
This change measures it; it switches no lifetime, changes no price and changes nothing of what is sent to the provider.

## What is measured

- `cache_ttl`: the cache lifetime a request asked for, read from every `cache_control` of its body (top level, `system[]`, `tools[]`, `messages[].content[]`): `none` without one, `5m` (also for one without `ttl`), `1h`, or `mixed`.
- `gap`: the class of the time from the sending of the session's previous accepted request of the same model to the sending of this one: `first`, `lt5m` (under 5 minutes), `5m_60m` (5 to 60 minutes), `gt60m`.
  The provider keeps a cache entry per model, so a request of another model in between does not count.
  The provider's cache clock runs from the start of a request, so the time is taken when the request is sent, on the guest's wall clock, which goes on while a VM rests.
- `subscription_changed`: whether another subscription record served the request than that previous request of the same model.
  It is not stated where that is not known: for a first request and where the gateway could not name the record of either request.
- The cache tokens of these requests: the reads, the writes, and the writes per lifetime as the provider's answer names them (`usage.cache_creation.ephemeral_5m_input_tokens`, `ephemeral_1h_input_tokens`).

Only a request the provider accepted (a status from 200 to 299) is measured and remembered; a refused one, a token count and a request with a cache mark of a form the gateway does not know carry no field.
The gateway remembers the previous request of each session and model in memory alone, at most 1024 of them.
So after its restart the next request of each session and model is `first` again, and so is one of a pair it forgot because more than 1024 others had a request since.
The gateway of every agent program that journals `usage` writes the fields by the same rule (`agent_guest.gateway.Gateway.measured`), in the direct form and in the relay form.
A request form without a cache mark gives `cache_ttl` `none`, and a retention it asks for in another form (`prompt_cache_retention`) is no lifetime of the measurement, so such a request carries no field.
An answer that names no split of the cache writes leaves the two counts out.
No field names a kind of subscription, and no kind decides whether a request is measured (KONZEPT E-100).

The classification on the guest is a measuring unit and no decision of the device (KONZEPT E-76).
The two bounds of `gap`, 5 and 60 minutes, are the two cache lifetimes of the provider, fixed in the enum of this contract.
Nothing on the device acts on a class: the guest writes it, the runner adds it up, and only the hub's two answers read it.
The hub cannot classify the requests itself, because a merged item holds the requests of ten seconds and one time.

## Guest journal (`guest/journal/record.json`, guest change `CACHE-LIFETIME`)

- `usage`: the optional `cache_ttl`, `gap`, `subscription_changed`, `cache_write_5m_tokens` and `cache_write_1h_tokens`.
- `cache_ttl` and `gap` come together; `subscription_changed` and the two counts only beside them.
- A record whose measurement is outside this contract loses its row of `cache` alone: the runner counts its tokens as before.
- Fixtures: `valid/cache-lifetime.json`, `valid/cache-lifetime-first.json`, `invalid/cache-ttl-unknown.json`, `invalid/gap-unknown.json`, `invalid/subscription-changed-null.json`, `invalid/cache-write-5m-negative.json`.

## Outbox (`outbox/objects.json`, `usage`)

- The optional `cache`: 1 to 48 rows `{gap, subscription_changed, cache_ttl, requests, cache_read_tokens, cache_write_tokens, cache_write_5m_tokens, cache_write_1h_tokens}`, one per gap, change and lifetime.
  `subscription_changed` is null where the journal record does not state it; the two split counts are 0 where the provider reported no split.
- Merging adds the rows of equal classes; requests without a measurement are in no row, so the rows may add up to less than `delta`.
- `delta`, the price and the charge of an item are the same with `cache` and without it.
- Fixtures: `valid/cache.json`, `invalid/cache-empty.json`, `invalid/cache-null.json`, `invalid/cache-gap-unknown.json`, `invalid/cache-without-change.json`, `invalid/cache-extra-field.json`, `invalid/cache-negative.json`.

## Outbox push (`api/device-outbox.request.json`)

- `needs` takes the name `cache` beside `ticks`, each at most once: a push that holds a `usage` item with `cache` names it ([ADR-062-needs-of-a-push](ADR-062-needs-of-a-push.md)).
  A hub from before refuses the whole push with `400 request_invalid`, because its `needs` is a closed list of `ticks` alone or unknown to it, and keeps no receipt of any item.
- Fixtures: `valid/needs-cache.json`, `valid/needs-both.json`, `invalid/needs-unknown.json`, `invalid/needs-repeated.json`, `invalid/needs-empty.json`.

## Totals (`common.json`)

- New `total`: an integer from 0 without a maximum, for an exact sum of counts over any number of items.
  A count of an item is at most 2^53 - 1 (`count`), but nothing bounds how many items a device sends, so a sum has no smaller bound to state.
  A reader that holds numbers as doubles reads it as an integer of any length to keep it exact above 2^53, as the agent tool does.
- The five counts of the rows in both answers below are a `total`.

## Device state (`api/device-state.response.json`)

- `subscriptions.usage_cache`: the constant true of a hub that takes `usage.cache`.
- Fixtures: `valid/subscriptions-usage-cache.json`, `invalid/subscriptions-usage-cache-false.json`.

## Hub

- Migration `20270102104500_cache_usage`: two tables of stored sums with the five counts.
  `hub.cache_usage_session` has one row per session, gap, change and lifetime, `hub.cache_usage_org_hour` one per organization, full UTC hour, model, gap, change and lifetime.
- Every row of an item's `cache` adds to both in the transaction of the item's counters, all rows of a push in one statement per table.
- The counts are `numeric`, as `core_seconds` of the runner usage is: the sums are exact and never leave their type, so no measurement fails a push or the charges in it.
  `bigint`, the type of `hub.token_usage`, would: a sum above 2^63 - 1 refuses the statement and with it the whole push, at every retry.

## API (`api/INDEX.json`)

| Endpoint | Right | Purpose |
|---|---|---|
| `GET /v1/sessions/{session}/cache` (`session-cache`) | `task:read` | the measurement of one session per gap, change and lifetime |
| `GET /v1/orgs/{org}/usage/cache` (`org-usage-cache`) | `org:member` | that of a workspace's sessions over at most 7 days, per model |

- New `api/session-cache.request.json` (no parameter) and `api/session-cache.response.json` (`session_id`, `rows`, at most 48).
- New `api/org-usage-cache.request.json` (`since` required, `until`) and `api/org-usage-cache.response.json` (`org_id`, `since`, `until`, `complete`, `rows` with `model_id`, at most 2000).
  `complete` is false when a bound cut the answer: more than 2000 rows, or more than 81,120 stored sums in the span, of which the newest are added up.
- In the answers `subscription_changed` is true, false or null, as on the item.
- Read log: the audit actions `read.session.cache` and `read.org.usage.cache` (`audit/read.session.cache.json`, `audit/read.org.usage.cache.json`, `enums/audit-actions.json`), each with an empty detail.
- Each endpoint has the default maximum response time of 500 ms (`docs/platform/measurements/response-times.csv`).
- Agent tool: `session cache --session` and `subscriptions cache --org [--since] [--until]`.

## Old and new side by side

- An older guest writes no field: the runner builds no row, and the item is as before.
- An older runner sends no `cache`: the hub writes no row of the two tables.
- A runner with the change sends `cache` only to a hub whose device state has `subscriptions.usage_cache`.
  What waits is written without it once the device state no longer has it.
- An item that was already written when the hub went back to a version from before `cache` is never refused alone there: the push names the need `cache` and is refused as a whole, without a receipt.
  The runner asks for the hub's position, and every such item above it goes under its number without `cache` and with its `parts`, so the hub still judges each request by its own time (`agent_runner.sync.push`).
  No item was refused, so an answer that gets lost on the way leaves no doubt whether the use was charged.
- A push that needs both names loses `cache` first, so a hub that knows `ticks` still takes combined `runtime` items as they are.
- Only when a still older hub refuses the form with `parts` as well, and that answer arrives, the item goes once more without them (`agent_runner.sync.resync.as_before`).
  A refused item counted nothing, so the use is counted once.
  A hub that knows `cache` and refuses the item alone is followed up in the same two steps.
- A runner that goes back to a version from before this change sends an item that is written without `cache` as it stands; one still written with it is refused alone by an older hub, as before this change.
- The runner raise `PR-5789` (kind `rule`) names the change of what a device sends.
