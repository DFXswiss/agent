# ADR-5789: The prompt cache is measured per model request

Status: Accepted (2027-01-02), built by the pull request that adds it.

- [KONZEPT](../KONZEPT.md): [E-87](../KONZEPT.md#e-87), [E-100](../KONZEPT.md#e-100), [E-66](../KONZEPT.md#e-66), [E-76](../KONZEPT.md#e-76)
- Deviates from DESIGN.md: no
- Summary: the guest gateway classifies every accepted model request by the cache lifetime it asked for, the pause before it and a change of the subscription; the hub keeps the cache reads and writes per class, and two endpoints and two commands read them.

(Numbered after its pull request, `adr/README.md`.)

## Context

- A model provider keeps a prompt cache entry for the lifetime a request asks for, five minutes or one hour.
  A write with the longer lifetime costs more, and a read is cheap with either.
- Which lifetime costs less depends on how long a session pauses between two requests, and on whether a change of the subscription loses the cache.
- The platform kept sums only: the guest gateway journaled four token totals per request, the runner merged them over ten seconds, and the hub kept them per session and per five-minute slot.
  No figure said after which pause a request read the cache or wrote it again.

## Decision

### 1. The guest gateway classifies a request it forwards

- `cache_ttl` is read from every `cache_control` of the parsed request body: `none`, `5m`, `1h` or `mixed`; a request form without a cache mark gives `none`.
  The body is forwarded byte for byte as before.
- `gap` is the class of the time from the sending of the session's previous accepted request of the same model to the sending of this one: `first`, `lt5m`, `5m_60m`, `gt60m`.
  The provider keeps a cache entry per model: a side request of another model does not renew the entry of the main model, so it does not shorten its pause.
  The time is taken when the request is sent, after the wait for a credential, because the provider's cache clock runs from the start of a request.
  It is the wall clock: the monotonic clock of a VM stops while the VM rests, and a rest is one of the pauses to be measured.
- `subscription_changed` compares the record that served the request with the record of that previous request of the same model.
  It is left out where one of the two is not known; nothing is guessed.
- Only a request the provider accepted is classified and remembered.
  A refused request wrote nothing to the cache and read nothing, so it does not count as the request before.
- The gateway remembers the previous request of each session and model in memory alone; after a restart the next request of each of these pairs is `first`.
  It remembers at most 1024 pairs and forgets the one without a request for the longest time first; the next request of a forgotten pair is `first` as well.
- The classification on the guest is a measuring unit, not a decision of the device ([E-76](../KONZEPT.md#e-76)).
  The two bounds of `gap` are the provider's two cache lifetimes, fixed in the enum of the contract, so the device chooses no threshold.
  Nothing on the device acts on a class: the gateway writes it and the runner adds it up.
  The hub cannot classify the requests itself, because a merged item holds the requests of ten seconds and one time.

### 2. The runner carries the classes and decides nothing

- A `usage` record with the fields becomes one row of the item's `cache`; merging adds rows of equal classes.
  A record whose measurement is outside the contract loses that row alone, and its tokens are counted: a measurement never costs the billing a request.
- `delta`, the price and the charge of an item stay as they are.
- The hub announces `subscriptions.usage_cache`; a runner sends `cache` only to such a hub.
- A hub that went back to before this change refuses an item that was already written with `cache` as a whole, and its answer does not name the field.
  The runner takes one newer field away per refusal, the newest first: the item goes again without `cache` and with `parts`, and without `parts` only when a still older hub refuses that form as well (`agent_runner.sync.resync.as_before`).
  Without `parts` the hub judges all requests of an item by its last time, so an item within which the use of the subscription changed would be charged wrongly at a hub that takes them.
  A refused item counted nothing, so nothing is counted twice.

### 3. The hub keeps stored sums in two additive tables

- `hub.cache_usage_session` has one row per session, gap, change and lifetime, at most 48 per session: 4 gaps, 3 changes and 4 lifetimes.
- `hub.cache_usage_org_hour` has one row per organization, full UTC hour, model, gap, change and lifetime, at most 48 per hour and model, whatever the number of sessions.
  The full hour and not the five-minute slot of `hub.token_usage`: a span holds a twelfth of the rows, and no reader needs a finer time.
- They are the two reads' own sums, so no figure of a request grows with the data ([E-87](../KONZEPT.md#e-87)).
  Rows per session and hour are not kept: no reader asks for them.
- A row names no subscription record.
  The change of the subscription is what the measurement asks for, and a record in the key would need the check of whether the record may serve the session.
- A push writes one statement per table for all its rows, in the transaction of the counters, and only when it has such rows.
- Every push writes the two tables in the same order, each in the order of its keys, as the last counters of this area at the end of its transaction.
  Pushes of one organization in the same hour add to the same rows, so one waits until the other has committed; two never wait for each other at once, so they cannot deadlock.
  The wait is short because the rows are taken at the end.
  Of 160 pushes, eight devices of one organization at a time, the slowest took 134.9 ms, and the longest statement, a wait included, 31.6 ms; without the measurement these were 124.4 ms and 23.0 ms ([V2.PR5789](../hub-call-inventory/V2.PR5789.md)).
- The counters only add, and no row is deleted ([E-66](../KONZEPT.md#e-66)).

### 4. Two endpoints and two commands read it

- `GET /v1/sessions/{session}/cache` answers the sums of one session to everybody who may read its task.
- `GET /v1/orgs/{org}/usage/cache` answers those of an organization's sessions per model over at most seven days to its members.
- Each is one statement by the primary key of its table and has the default maximum of 500 ms ([E-87](../KONZEPT.md#e-87)).
- The read of a session takes its stored rows as they are, at most 48, whatever its age.
- The read of an organization adds up the stored hours of its span per model and class.
  That range is fixed: a span of seven days touches at most 169 full hours, with at most 48 classes of each model.
  A device names the model, so the number of models alone would not bound it: the statement reads at most 81,120 stored rows, the newest first, which is ten models with every class in every hour.
  `complete` is false when that bound or the one of 2000 rows per answer cut it.
- The slowest request took 12.9 ms for a session with all 48 rows and 78.7 ms for an organization with more rows than that bound ([M-PR5789](../hub-call-inventory/M-PR5789.md)).
- `agent-platform session cache` and `agent-platform subscriptions cache` show the answers as they are.
- No page of the web client shows them: the measurement answers a question of the operator, and the two commands are enough for it.

### 5. Every subscription kind alike

- No field, column or branch names a kind of subscription ([E-100](../KONZEPT.md#e-100)).
- The gateway of every registered kind's agent program classifies its requests by the same method, in the direct form and in the relay form; the runner, the hub, the endpoints and the commands take the rows of every agent program.
- What differs is the request form of the provider, and it stays with that form: one without a cache mark gives the `cache_ttl` `none`.
  An answer that names the cache reads and no cache write gives 0 writes.

## Consequences

- The measurement is active wherever its code is deployed; it has no switch.
- The rows count only classified requests, so they may add up to less than the usage counters.
- `first` counts more than the true first requests.
  A restart of the gateway adds one for each session and model that has another request after it, so none or several.
  A pair forgotten because more than 1024 others had a request since adds one without a restart.
- The sums of a session name no model and no hour, and those of an organization name no session: a question that needs both has no answer in them.
- The guest's wall clock decides the class of a pause; a clock that is wrong after a rest puts the first request after it in the wrong class.

## Alternatives considered

- Sending one item per request: rejected, the runner merges the usage of ten seconds to keep the outbox small.
- The seconds of the pause in place of its class: rejected, rows of classes merge and add, seconds do not.
- A row per subscription record: rejected, see section 3.
- One row per session, hour, model and class, added up by each read: rejected after the first form of this change had it.
  The read of an organization grew with its sessions and that of a session with its age, which [E-87](../KONZEPT.md#e-87) forbids however fast it is today.
  What spoke against stored sums, that pushes of one organization wait for the same rows, is measured and stays far within the maximum (section 3).
- A job that adds the sums up behind the pushes, as for `hub.token_usage`: rejected, it needs rows to add up from, late rows and a position, and the wait it would avoid is short.
- Without the bound on the stored rows of a read: rejected, the number of models is what devices send.
- Classifying at the hub from the times of the items, so that the device only reports: rejected, a merged item holds the requests of ten seconds and one time, so the hub does not know the pause between two requests.
  The classes stay a unit the guest measures in, with the bounds of the contract and without any effect on the device (section 1).
