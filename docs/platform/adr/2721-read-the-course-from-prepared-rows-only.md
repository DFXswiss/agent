# ADR-2721: Read the course of the subscriptions from prepared rows only

Status: Accepted (2026-12-24), the orchestrator's decision of 2026-12-24 (option A for the two open points of V11), reversible by the owner.
Amends [ADR-2469](2469-page-the-course-of-the-subscription-summary.md) points 3 and 4 and [ADR-091](091-subscriptions-at-a-glance.md) §3c; builds on the step tables of #2448 and their backfill of #2458.

- [KONZEPT](../KONZEPT.md): [E-87](../KONZEPT.md#e-87), [E-30](../KONZEPT.md#e-30), [E-04](../KONZEPT.md#e-04)
- Deviates from DESIGN.md: no
- Summary: Every value of the course of `GET /v1/me/subscriptions/summary` comes from a row written with the sample, never from a sample read in the request: the step rows, and after the newest sample of a subscription the stretches of its figure in `hub.subscription_newest` and `hub.operator_newest`.
  A span the kept steps do not hold is answered on the one they hold, and `history` names it.
  After every start of the database server the hub reads what the summary reads once before it lends a connection.

(Numbered after its pull request, `adr/README.md`.)

## Context

The owner's rule (ADR-1191): every request of the Agent API and every statement within 100 ms, each single one; a raised limit, a timeout or an error response never excuses an overrun.
After #2469 two points of the summary stayed open ([V11](../hub-call-inventory/V11.md)).

The first: some requests still read samples and computed figures from them.
These were the step that holds now, every step after a subscription's newest sample, the steps before a change of the record's owner, a span off the kept grid or older than its length keeps, and every span while the backfill was not done.
So a value of the course had two sources, and a span of 90 days before the backfill read every sample of it.

The second: after a restart of the database with a cold disk cache single requests took up to 203 ms.
Statements outside the course waited as well: a read of `hub.org` of four pages took 130.0 and 166.9 ms.
Neither the page size nor autovacuum caused it; the first reads of a server that just started wait for its disk.

## Decision

1. **One source per value.**
   The figure of a subscription at a time is that of its newest sample before it.
   A step that ends no later than the newest sample has its step row (`hub.subscription_step`, `hub.operator_step`).
   Every later step, the one that holds now included, takes the figure of the newest sample's row at the step's time.
   No request reads a sample for the course, and no other code computes a value of it.
2. **The newest sample's row.**
   A figure changes after its sample only at times the sample itself names: the resets of its windows and the releases of its states.
   So the write path stores it once as the stretches between them (`steps.stretches`): `starts`, `general` and `fable`, per record and owner in `hub.subscription_newest`, and per device, token file and whether the sample read it in `hub.operator_newest`.
   The figures are those of `summary.sample_free`, the function the step rows use.
3. **A late sample.**
   It writes the steps it is the newest sample before, and the newest row only when no later one is stored.
   A row takes only a sample that is not older than the one it holds, so the order of arrival changes nothing.
   A sample never read that replaced a read one of its bucket takes the file's newest read row back to the read sample before it.
4. **A former owner.**
   Step rows and newest rows are kept per owner.
   An own record counts the caller's samples alone: a step before the first of them is null.
   Before, the newest sample before the span counted whoever owned the record then, so the same step had a value or none depending on the span asked for.
5. **A shared subscription.**
   It counts the samples of every owner, per step the newest one.
   From the former owner's newest sample on its figure counts until the new owner's first sample, so a change of owner leaves no gap.
6. **The span.**
   The hub answers on the kept step lengths of 300, 1800, 7200 and 21600 s: the longest one no longer than the step asked for that still keeps the start, else the shortest that keeps it, with the ends rounded outwards.
   `history` names the `since`, `until` and `step` it holds.
   Every span of the web and the agent tool lies on that grid and is answered as asked.
   A step cut by the end of the span is answered whole.
   No span is refused that was answered before.
7. **The backfill.**
   The job `subscriptions.fill_steps` writes the newest rows of the samples kept before, after the steps: `steps.FILL_NEWEST` samples per transaction, each found by one probe of an index, backwards through the pairs of record and owner and then of device and token file, with a cursor moved in the same transaction.
   It begins right after the hub's start.
   Until it is done a value may be missing, and the answer says so: `history_page.prepared` is false, the web and the agent tool name the course incomplete, and the card "Model availability" draws no past.
   The request never falls back to the samples.
8. **The start of the database.**
   The served pool runs the summary's reads once per start of the database server on the first connection it opens, for both lanes together and before any connection is lent (`pool.Rehearsed`, `subscriptions.rehearsal`).
   It reads per person with a live browser session what a request without a course reads, then the prepared rows of every subscription and token file in the four lengths, in small statements of their own.
   It ends after 10 seconds at the latest.
   An error of it is logged and never keeps the hub from opening.

Rejected:

- Writing the steps after the newest sample by a job: a row per subscription and step for every subscription nobody measures any more, and a value that is late by the job's interval.
- A table of the samples' figures at now, renewed by a job: a second source for the value of the current step.
- `pg_prewarm`: it reads whole tables of any size, needs an extension on every database and does not cover the catalog pages the statements need.
- Refusing a span off the grid: clients asked for such spans and got an answer.

## Consequences

- An own record with a former owner has no value before the caller's first sample, where a value of the former owner stood for some spans.
- A subscription keeps one row more per owner, a token file at most two per device.
- After a restart of the database under a running hub a borrower waits for its connection until the rehearsal ends.
  A request that comes while the database is down or restarts cannot be answered within 100 ms, with or without it.
- What the rehearsal does not reach within its 10 seconds, and the rows of a person without a live session, the first request reads from the disk.
- The course needs no switch: the prepared rows are the only way it is read.
