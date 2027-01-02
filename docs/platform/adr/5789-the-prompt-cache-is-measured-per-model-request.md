# ADR-5789: The prompt cache is measured per model request

Status: Proposed (2027-01-02), with the pull request that builds it.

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

- `cache_ttl` is read from every `cache_control` of the parsed request body: `none`, `5m`, `1h` or `mixed`.
  The body is forwarded byte for byte as before.
- `gap` is the class of the time from the sending of the session's previous accepted request to the sending of this one: `first`, `lt5m`, `5m_60m`, `gt60m`.
  The time is taken when the request is sent, after the wait for a credential, because the provider's cache clock runs from the start of a request.
  It is the wall clock: the monotonic clock of a VM stops while the VM rests, and a rest is one of the pauses to be measured.
- `subscription_changed` compares the record that served the request with the record of the request before.
  It is left out where one of the two is not known; nothing is guessed.
- Only a request the provider accepted is classified and remembered.
  A refused request wrote nothing to the cache and read nothing, so it does not count as the request before.
- The gateway remembers the previous request of each session in memory alone; after a restart the next request is `first`.
- The classes are fixed units of the measurement, not a decision of the device ([E-76](../KONZEPT.md#e-76)): the gateway reports them and acts on none.

### 2. The runner carries the classes and decides nothing

- A `usage` record with the fields becomes one row of the item's `cache`; merging adds rows of equal classes.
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
- Each is one statement over one range of an index and has the default maximum of 500 ms ([E-87](../KONZEPT.md#e-87)).
  The range of a session is its own rows, one per hour and class; the range of an organization is bounded by the seven days, and its answer by 2000 rows.
- `agent-platform session cache` and `agent-platform subscriptions cache` show the answers as they are.
- No page of the web client shows them.
  The statement sums the rows while it answers; a page would need stored sums first ([E-101](../KONZEPT.md#e-101)).

### 5. Every subscription kind alike

- No field, column or branch names a kind of subscription ([E-100](../KONZEPT.md#e-100)).
- The runner, the hub, the endpoints and the commands take the rows of every agent program.
- Open: only the gateway of the first agent program classifies its requests.
  The gateways of the other programs and the relay write no field, so their sessions have no row yet.
  Their request form carries no cache mark, and their answer names no cache write; the pause and the change of the subscription could be reported there as well.

## Consequences

- The measurement is active wherever its code is deployed; it has no switch.
- The rows count only classified requests, so they may add up to less than the usage counters.
- A session whose guest restarted has one more `first` request than it had starts.
- The guest's wall clock decides the class of a pause; a clock that is wrong after a rest puts the first request after it in the wrong class.

## Alternatives considered

- Sending one item per request: rejected, the runner merges the usage of ten seconds to keep the outbox small.
- The seconds of the pause in place of its class: rejected, rows of classes merge and add, seconds do not.
- A row per subscription record: rejected, see section 3.
- Computing the classes at the hub from the times of the items: rejected, an item holds the requests of ten seconds and one time.
