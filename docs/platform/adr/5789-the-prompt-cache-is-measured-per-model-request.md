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
- The gateway remembers the previous request of each session and model in memory alone; after a restart the next request is `first`.
  It remembers at most 1024 of them and forgets the one without a request for the longest time first.
- The classification on the guest is a measuring unit, not a decision of the device ([E-76](../KONZEPT.md#e-76)).
  The two bounds of `gap` are the provider's two cache lifetimes, fixed in the enum of the contract, so the device chooses no threshold.
  Nothing on the device acts on a class: the gateway writes it and the runner adds it up.
  The hub cannot classify the requests itself, because a merged item holds the requests of ten seconds and one time.

### 2. The runner carries the classes and decides nothing

- A `usage` record with the fields becomes one row of the item's `cache`; merging adds rows of equal classes.
  A record whose measurement is outside the contract loses that row alone, and its tokens are counted: a measurement never costs the billing a request.
- `delta`, the price and the charge of an item stay as they are.
- The hub announces `subscriptions.usage_cache`; a runner sends `cache` only to such a hub.

### 3. The hub keeps one additive table

- `hub.cache_usage` has one row per session, full UTC hour, model, gap, change and lifetime, with the requests and their cache tokens.
- An hour and not the five-minute slot of `hub.token_usage`: a span holds a twelfth of the rows, and no reader needs a finer time.
- The row names no subscription record.
  The change of the subscription is what the measurement asks for, and a record in the key would need the check of whether the record may serve the session.
- All rows of a push are written in one statement, in the transaction of the counters, and only when a push has such rows.
- The counters only add, and no row is deleted ([E-66](../KONZEPT.md#e-66)).

### 4. Two endpoints and two commands read it

- `GET /v1/sessions/{session}/cache` answers the sums of one session to everybody who may read its task.
- `GET /v1/orgs/{org}/usage/cache` answers those of an organization's sessions per model over at most seven days to its members.
- The sum of each is one statement whose filter fits the primary key or the index `cache_usage_org`; the planner may still read the table whole when the filter takes a large part of it.
  Each has the default maximum of 500 ms ([E-87](../KONZEPT.md#e-87)).
  The range of a session is its own rows, one per hour and class; the range of an organization is bounded by the seven days, and its answer by 2000 rows.
  With six times the rows of a week in production for the organization, on a table with 953,496 rows, the slowest request took 169.5 ms, and that of a session with a year of hours 28.5 ms ([M-PR5789](../hub-call-inventory/M-PR5789.md)).
- `agent-platform session cache` and `agent-platform subscriptions cache` show the answers as they are.
- No page of the web client shows them.
  The statement sums the rows while it answers; a page would need stored sums first ([E-101](../KONZEPT.md#e-101)).

### 5. Every subscription kind alike

- No field, column or branch names a kind of subscription ([E-100](../KONZEPT.md#e-100)).
- The gateway of every registered kind's agent program classifies its requests by the same method, in the direct form and in the relay form; the runner, the hub, the endpoints and the commands take the rows of every agent program.
- What differs is the request form of the provider, and it stays with that form: one without a cache mark gives the `cache_ttl` `none`.
  An answer that names the cache reads and no cache write gives 0 writes.

## Consequences

- The measurement is active wherever its code is deployed; it has no switch.
- The rows count only classified requests, so they may add up to less than the usage counters.
- A session whose guest restarted has one more `first` request than it had starts.
- The guest's wall clock decides the class of a pause; a clock that is wrong after a rest puts the first request after it in the wrong class.

## Alternatives considered

- Sending one item per request: rejected, the runner merges the usage of ten seconds to keep the outbox small.
- The seconds of the pause in place of its class: rejected, rows of classes merge and add, seconds do not.
- A row per subscription record: rejected, see section 3.
- Sums per organization, hour, model and class written with the push: rejected, the read of the rows stays far within its maximum at six times the volume (section 4), and every push of an organization would wait for the same rows of sums.
- Classifying at the hub from the times of the items, so that the device only reports: rejected, a merged item holds the requests of ten seconds and one time, so the hub does not know the pause between two requests.
  The classes stay a unit the guest measures in, with the bounds of the contract and without any effect on the device (section 1).
