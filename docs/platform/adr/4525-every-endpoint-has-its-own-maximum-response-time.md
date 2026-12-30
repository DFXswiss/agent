# ADR-4525: Every endpoint has its own maximum response time

Status: Accepted (2026-12-30), on the owner's order of that day.
It amends [ADR-1191](1191-every-hub-api-call-answers-within-100-ms.md), [ADR-3753](3753-software-tests-and-the-100-ms-measurement-are-separate.md) and every earlier record that states 100 ms for a request or a statement of the hub, or 50 ms for a request a page waits for, as the bound.

- [KONZEPT](../KONZEPT.md): [E-87](../KONZEPT.md#e-87)
- Deviates from DESIGN.md: no
- Summary: every endpoint of the hub has its own maximum response time in the list of the response times, 500 ms by default, and a higher one only with its reason in the same row; every single request and every statement behind it stays within it, every page has its own maximum in the list of the page times, and the open calls of ADR-1191 end.

(Numbered after its pull request, `adr/README.md`.)

## Context

Until this decision one bound held for every call of the hub: 100 ms for each request and each statement behind it (ADR-1191).
A request that a held page waits for had 50 ms.
Calls whose nature does not fit that bound stood in a list of open calls, without any bound of their own.

The owner ordered on 2026-12-30 that each endpoint gets its own maximum.
The order covers the decision below, except for the points this record names as readings.

## Decision

### 1. The maximum of an endpoint

- Every endpoint has its own maximum response time.
  It stands in the column `max_ms` of the endpoint's row in [`response-times.csv`](../measurements/response-times.csv), and nowhere else.
- The default is 500 ms, and every existing endpoint gets a maximum with this decision.
- A maximum above the default needs a reason in the column `max_reason` of the same row.
  A row without a maximum, or with one above the default and without a reason, makes the check red, also while the row is ignored.
  A review judges whether the reason holds.
- A maximum below the default needs no reason.
- Every single request stays within the maximum of its endpoint.
  No average and no percentile excuses a request over it, and no timeout and no error answer conceals one.

### 2. Statements

The separate bound of 100 ms for a statement is gone.
A statement may take the default of 500 ms, and behind an endpoint with a higher maximum as long as that endpoint.
A statement of a job or a thread, which has no endpoint, has the default.

### 3. Pages

- Every page has its own maximum in the list of the page times, [`page-times.csv`](../measurements/page-times.csv), 500 ms by default, with the same two columns and one row per page and project (desktop and phone).
- The maximum of a page on the phone is never below its maximum on the desktop and never below 400 ms, the floor for a CPU that is throttled on purpose.
- The separate bound of 50 ms for a request a page waits for is gone: such a request holds the maximum of its endpoint.

### 4. A request over its maximum

- In DFXswiss/agent, DFXswiss/wallet-api and DFXswiss/front-api a request over its maximum is a priority 1 defect and is repaired.
- In DFXswiss/app and the private API repository it is documented with its figures and its cause and holds no merge.

### 5. What stays

- `ignored_until` stays, and it covers the measurement alone.
- The separation of the software tests from the measurement (ADR-3753) stays: no test fails for a time over a maximum.
- What is measured, from where to where, stays as section 2 of ADR-1191 says.
- The ways of repair of section 4 of ADR-1191 stay.

### 6. Readings of the order

The session that carried out the order read these points out of it; they are no words of the owner:

- No list of exemptions and no list of open calls remains.
  A call that was open under section 5 of ADR-1191 has the default like any other, or a higher maximum with its reason.
- "It is slow today" alone is no reason for a higher maximum.
  A reason names what in the nature of the call takes the time.
- The recorded violations are judged again with the new maximum: one within it leaves the list, and one over it stays.
- The documents of the other repositories are named `docs/response-time-rule.md` and `docs/response-time-inventory.md`.

### 7. The higher maxima of this decision

Four endpoints have more than the default:

- `POST /v1/me/host/poll`, 20 500 ms: the long poll of the laptop bridge is held up to 20 s by design, plus the default for the hub's own work.
- `POST /v1/device/host/request`, 20 500 ms: the hub holds the request up to 20 s for the bridge's answer, plus the default.
- `POST /v1/device/loki/query`, 20 500 ms: the request of a runner without `loki.pending` waits up to 20 s for the log store, plus the default.
- `GET /downloads/runner/{name}`, 60 000 ms: the answer is the whole runner package, so its size and the client's network set the time; the value is the runner's own timeout for one step of the fetch.

A later change of a maximum changes the list and not this record.

WebSockets, streams, the static files and the calls with a large body keep the default.
The hub times a WebSocket to its accept and a stream to the start of its answer, so the time a channel stays open is no answer time.

### 8. How the hub judges

- A request is judged by the maximum of its route.
- A statement is judged by the higher of the default and the maximum of its request.
- The hub reads the maxima from `src/agent_hub/http/maximum_table.py`, which `scripts/response_times.py` generates from the list.

### 9. What changes in ADR-1191

- Sections 1, 3, 4 and 7: "100 ms" reads "the maximum of the endpoint", and for a statement the bound of section 2 above.
- Section 4: a maximum is never raised without a written reason that holds.
- Sections 5 and 6: the list of the open calls and their special duty end; every call has the full duty of section 6.
- Section 8: the stricter bound of 50 ms ends.
- Section 9: a place whose bound or wait is above the maximum of the calls it touches stays open as a place, such as the statement timeout of 10 s of a task query or the wait of 30 s for a connection.
  A target for a percentile of a chain, such as PERF-03, is no maximum of an endpoint and no open place: each call in the chain stays within the maximum of its endpoint.

## Consequences

- The rule stands in [docs/a38.md](https://github.com/DFXswiss/agent/blob/develop/docs/a38.md#response-times), and [CONTRIBUTING.md](https://github.com/DFXswiss/agent/blob/develop/CONTRIBUTING.md#every-hub-call-within-its-maximum) says how this repository applies it.
- An earlier record, a measurement note or an entry of the inventory that names 100 ms or 50 ms as the bound keeps its text and its figures.
  Such a bound held at that time; since 2026-12-30 the maximum of the endpoint holds.
- A violation leaves [the inventory](../hub-call-inventory.md) when none of its recorded figures is over the maximum, and git keeps its history.
- A new endpoint gets its row with the default from `python3 scripts/response_times.py --routes`.

## Alternatives

- One higher bound for all calls: rejected, because a held request and a plain read would share it, and the bound of the plain read would say nothing.
- A list of exemptions beside the bound: rejected, because an exempt call has no bound at all, while a justified maximum still judges it.
- The maxima in the code of the routes: rejected, because the measured value, the maximum and its reason belong side by side in the row a review reads.
