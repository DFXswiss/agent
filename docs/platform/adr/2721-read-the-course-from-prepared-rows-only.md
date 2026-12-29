# ADR-2721: Read the course of the subscriptions from prepared rows only

Status: Accepted (2026-12-24), the orchestrator's decision of 2026-12-24 (option A for the two open points of V11), reversible by the owner.
Point 7 amended 2026-12-26 by #2897: the backfill of a token file checks its samples before it writes, and `prepared` is read before the rows; amended again by #2958: the check of the newest rows after a start.
Points 10 and 11 added 2026-12-27 by #3134: the figures are ordered and their answer is fetched, and the course comes whole.
Amended by [ADR-538](538-a-runner-is-only-hardware.md) section 5a (2026-12-27, pull request #3401): a token file is no subscription any more, so the course, its backfill, its checks and its rehearsal handle records alone.
What the points below say of token files, `hub.operator_step` and `hub.operator_newest` describes the time before; the migration `20261227165119_no_token_files` emptied these tables.
Amends [ADR-2469](2469-page-the-course-of-the-subscription-summary.md) points 3 and 4 and [ADR-091](091-subscriptions-at-a-glance.md) §3c; builds on the step tables of #2448 and their backfill of #2458.

- [KONZEPT](../KONZEPT.md): [E-87](../KONZEPT.md#e-87), [E-30](../KONZEPT.md#e-30), [E-04](../KONZEPT.md#e-04)
- Deviates from DESIGN.md: no
- Summary: Every value of the course of `GET /v1/me/subscriptions/summary` comes from a row written with the sample, never from a sample read in the request: the step rows, and after the newest sample of a subscription the stretches of its figure in `hub.subscription_newest`.
  A span the kept steps do not hold is answered on the one they hold, and `history` names it.
  At its start the hub reads once what the summary reads, before it lends a connection.
  After a restart of the database under a running hub one thread finds the broken connections and opens new ones, one at a time and without the warm-up.
  The request itself leaves an order and answers at once; one thread of the hub makes the answer, and the client fetches it.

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
   A step that ends no later than the newest sample has its step row (`hub.subscription_step`).
   Every later step, the one that holds now included, takes the figure of the newest sample's row at the step's time.
   No request reads a sample for the course, and no other code computes a value of it.
2. **The newest sample's row.**
   A figure changes after its sample only at times the sample itself names: the resets of its windows and the releases of its states.
   So the write path stores it once as the stretches between them (`steps.stretches`): `starts`, `general` and `fable`, per record and owner in `hub.subscription_newest`.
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
   The job `subscriptions.fill_steps` writes the newest rows of the samples kept before, after the steps: one sample per transaction, found by one probe of an index, backwards through the pairs of record and owner, with a cursor moved in the same transaction.
   A transaction locks the row of one pair alone, so it never waits in a circle with a write that stores several samples.
   Its commit does not wait for the disk (`synchronous_commit` off for that transaction only), and neither does one of `subscriptions.fill_usage_hours`, whose commits took up to 103.8 ms: a crash of the database forgets such a step as a whole, and the job does it again.
   It begins 5 to 10 seconds after the hub's start (since #3143; before, right after it).
   Until it is done a value may be missing, and the answer says so: `history_page.prepared` is false, the web and the agent tool name the course incomplete, and the card "Model availability" draws no past.
   The request never falls back to the samples.
   It reads whether the backfill is done before it reads the rows, so a backfill that ends in between never makes an incomplete page look prepared.
   Until 2026-12-27 it did the same for the token files, holding the device's row of `hub.device_stream`, because a sample never read may replace a token file's read one while a step works with it.
   The migration `20261226121933_subscription_step_repair` removed such rows an earlier backfill had left.
   An earlier hub release that still writes after the migration, or after a rollback, stores samples without their newest row.
   So after each start the job `subscriptions.check_newest` goes once over the pairs of record and owner, and brings a newest row up to the newest stored sample; it works like the backfill, one pair per transaction, and never waits for a push.
   Such a release also deletes samples without their newest row, so the job then goes over the rows themselves and removes those of a pair without any sample.
   A read row later than the read sample a step found goes only when its own sample is no longer stored: a push may have stored it after the step looked.
8. **The hub's start.**
   While the served pool opens its lanes it runs the summary's reads once, on the first connection it opens, for both lanes together and before any connection is lent (`pool.Rehearsed`, `subscriptions.rehearsal`).
   It reads for at most 100 persons with a live browser session, and 10 sessions of each, what a request without a course reads, then the prepared rows of every subscription in the four lengths, in small statements of their own.
   It ends after 10 seconds at the latest.
   An error of it is logged and never keeps the hub from opening.
9. **A restart of the database under a running hub.**
   One thread opens every connection of both lanes (`agent_hub.db.opener`), at the hub's start and as long as it serves.
   It watches the sockets: when the server closes one, the pool checks its idle connections at once, before a borrower meets a broken one.
   While the database does not answer it tries one connection every 20 ms; then it opens the others one after the other, 30 ms apart, or without a pause while a borrower waits.
   A connection that replaces a broken one, or that a borrower waits for, is lent without the warm-up and without a rehearsal.
   Its first statement therefore reads the system catalogs as well, an open violation of ADR-1191 after a restart of the database's machine ([V16.PR4284](../hub-call-inventory/V16.PR4284.md)).
   One that replaces a connection of the pool's highest age (an hour) is warmed as at the start.
   The number of connections stays at 10 per lane: the pool still decides how many there are and asks for each.
   The thread uses the public interface of psycopg_pool alone (`connection_class`, `kwargs`, `num_workers`, `check`, `get_stats`); the two private names the hub's pool needs stay in `HubPool`.
   psycopg_pool is pinned to 3.3.4 in the extras `hub` and `platform-test`, and `tests/platform/hub/db/test_opener.py` fails when the installed version is another one.
   The pool checks a connection itself before it lends it and gives a broken one back at once (`HubPool.getconn`).
   psycopg_pool's own check pauses the borrower one second after the first broken connection and twice as long after each further one, so the first borrower after a restart got no connection within 10 seconds, also before this change.
10. **The figures are ordered, and their answer is fetched.**
    The hub is one process per database and its interpreter runs one thread at a time, so summaries computed inside their requests wait for each other's processor time.
    So the request computes nothing: it leaves an order and answers at once, as [ADR-1191](1191-every-hub-api-call-answers-within-100-ms.md) section 4 ("accept and return") asks for longer work.
    - A request without a kept `order` leaves one (`agent_hub.subscriptions.orders`) and answers with `order {id, state}` and without figures.
      The client asks again with that ID and its other parameters unchanged until the answer holds the figures.
    - One thread of the hub (`agent-hub-summary`) reads, computes and encodes the answers one after the other, outside every request.
      The request that fetches one sends the prepared bytes.
    - An order's work begins after the request that left it, and its figures are those of the time it begins, so no figure is older than its request.
      A span without an end ends at that time as well.
      Requests of one user for the same figures share an order that has not begun, and never one that has.
      One lock holds the orders that wait and the one being made, so none changes between the two while a request shares or drops it, and the hub's stop finds the one being made.
    - An order belongs to the user who left it; anybody else's request with its ID leaves an order of its own.
      The token use per hour is ordered the same way ([ADR-2880](2880-the-token-use-per-hour-is-read-from-day-rows.md) point 9), on the same thread and under the same limits; an order also belongs to its route and organization.
    - An answer lies in the memory of the process for 60 seconds, at most 64 of them.
      An order no longer kept, also after a restart of the hub, is an unknown one, and the request with it leaves a new one.
    - No order is refused and none has a time limit.
      A user with more than eight orders not begun loses the oldest of them; no client leaves that many.
    - A failure of the work is the answer of the request that fetches it, so it stays visible.
    - The course comes whole in one answer and no longer in pages, since no request waits for it.
      The work still reads it `coursepages.PAGE` subscriptions at a time, so every statement stays small.
      `history_page` keeps its fields: `next` is null, `counted` is `total` and `restarted` is false; `cursor` is accepted and ignored.
    - An agent tool from before this change reports `response_invalid` for the summary until it is updated.
      A second way that answers with the figures at once would keep the work inside the request, so there is none.
    - Since 2026-12-27 the use of a chosen span is ordered the same way ([ADR-103](103-subscription-usage-per-person.md) section 9, SUB-USAGE-ORDER): the same thread makes it, and an order is found only for the read it was left for.
11. **Less work per answer.**
    - The verdict of a subscription of another owner reads the digest the database keeps of the record's stored bytes (`record_digest`, [ADR-1963](1963-the-access-decision-reads-a-prepared-candidate-list.md) section 3) instead of the bytes, when the hub's process keeps the check of these bytes.
      The kept check is found by the digest and the author's key; the key, the epochs, the owner and the kind are read at every verdict as before.
      A record without a kept check is read and judged whole.
    - The limits of all records are one read, a kind of row the caller has none of is not looked up further, and the transaction runs without JIT compilation from its first statement on.
    - The connection is given back before the computation.

Rejected:

- A second process that answers: exactly one hub process serves a database ([spec-deviations.md](../spec-deviations.md)), and the orders, the kept checks and the streams live in its memory.
- An answer kept for later requests: it would be a second source for its values, and every change of a record, a reading or a limit would have to void it.
  The answer of an order is none: it was read after the request that left the order, and only its user fetches it.
- Orders kept in the database with a job that works them off: a write and a read per request more, for an answer nobody needs after a restart; the client's next request leaves a new order.
- The work inside the request, with at most one, two or three summaries at a time and the others waiting: with three, 16 of 240 requests went over 100 ms with six at once and 130 of 320 with eight ([F-PR3134](../hub-call-inventory/F-PR3134.md)).
  The wait for a turn is part of the request, whatever the number.
- More than one thread that makes the answers: the interpreter runs one at a time, so they are ready no sooner and take more of it from the requests beside them.
- Writing the steps after the newest sample by a job: a row per subscription and step for every subscription nobody measures any more, and a value that is late by the job's interval.
- A table of the samples' figures at now, renewed by a job: a second source for the value of the current step.
- `pg_prewarm`: it reads whole tables of any size, needs an extension on every database and does not cover the catalog pages the statements need.
- Refusing a span off the grid: clients asked for such spans and got an answer.
- The rehearsal after every restart of the database with the borrowers waiting for it: the first request took 330 to 366 ms instead of 148 to 199 ms, 12 of 360 requests went over 100 ms instead of 11, and the wait may last up to 10 seconds.
- The rehearsal beside the requests after such a restart: as many requests over 100 ms as without it (11 of 360) and a slower first one (244 to 322 ms instead of 148 to 199 ms) on one core.
  Both were measured before the thread of decision 9.
- The warm-up of every connection before it is lent after such a restart: 87 to 158 ms of the first request on one core; with the thread of decision 9 and the warm-up 10 of 640 requests went over 100 ms, without it none.
- psycopg_pool's own opening: it pauses 1, 2, 4 seconds and so on after an attempt that failed, so the first request after 8 seconds of downtime took 5.4 to 6.7 seconds.
- Always a pause between two openings, also while a borrower waits: with six requests at once after a cold restart 19 of 72 went over 100 ms on four cores instead of 11; on one core the slowest was lower (193 ms instead of 289 ms), and more went over (31 of 48 instead of 27).
- Small reads of the system catalogs on a connection before a borrower gets it (#4275, taken out again by #4284): with six requests at once and an empty page cache 64 of 1,149 went over 100 ms instead of 27 of 1,112 on one core.
  No variant of them kept every request within 100 ms ([V16.PR4284](../hub-call-inventory/V16.PR4284.md)).

## Consequences

- An own record with a former owner has no value before the caller's first sample, where a value of the former owner stood for some spans.
- A subscription keeps one row more per owner.
- After a restart of the database under a running hub a single request took at most 65 ms on one core and 58 ms on four ([F-PR2721](../hub-call-inventory/F-PR2721.md)), measured on 2026-12-25.
  On 2026-12-29, on other machines and with an empty page cache, it took at most 88.8 ms on one core and 111.4 ms on four, where 4 of 849 went over 100 ms ([V16.PR4284](../hub-call-inventory/V16.PR4284.md)): a remaining violation too.
- Of six requests at once right after such a restart with an empty disk cache some still go over 100 ms: 11 of 72 on four cores, at most 138 ms.
  Each of them meets a new connection without caches and reads from the disk, at the same time as the other five.
  That is a remaining violation of ADR-1191; this decision does not excuse it.
  That was measured before decision 10, with the work of the summary inside its requests.
  With decision 10 none of 243 requests of the summary went over with six at once right after such a restart, at most 54.6 ms, and none of 5,345 without a restart with up to ten at once, at most 94.2 ms ([F-PR3134](../hub-call-inventory/F-PR3134.md)).
  On 2026-12-29, on other machines and with an empty page cache, some went over again with six at once: 27 of 1,112 on one core, at most 142.5 ms, and 31 of 757 on four, at most 140.1 ms ([V16.PR4284](../hub-call-inventory/V16.PR4284.md)); in a later run 45 of 796 on four cores, at most 175.3 ms ([V16.PR4315](../hub-call-inventory/V16.PR4315.md)).
  After a restart of the database alone, with a full page cache, 1 of 707 and 1 of 691 went over on four cores, at most 108.9 ms (V16.PR4315).
  So both cases stay remaining violations of ADR-1191 with decision 10 too.
- A push waits at most 4.0 ms for the device's row a step of the backfill holds ([F-PR2958](../hub-call-inventory/F-PR2958.md)).
- A single request still goes over 100 ms when one of its commits meets a stall of the disk: in a test VM at most 192.2 ms, 139.2 ms of it the `COMMIT`, and at most 454.0 ms on develop without this change (F-PR2721).
  The disk of that VM stalls without PostgreSQL as well, and develop without this change fails the same test.
  That too is a remaining violation of ADR-1191 and keeps V11 open; the disk is repaired in a task of its own, and until 2027-01-24 the red run `hub/models: subscriptions` is ignored ([ADR-2777](2777-a-row-of-the-two-lists-can-be-ignored-until-a-time.md)), by the owner's decision of 2026-12-26.
- The figures appear after two requests at least, the second 0.1 seconds after the first; with several orders at once each waits for those before it, outside every request.
- A request that comes while the database is down waits for it.
- A database host that vanishes without closing its connections shows no sign on the sockets: a request on such a connection waits for the network, and an attempt to connect up to 10 seconds, as before.
- An update of psycopg_pool is a change of its own: both pins, and the tests that name what the hub relies on.
- What the rehearsal does not reach within its 10 seconds, and the rows of a person without a live session, the first request reads from the disk.
- The course needs no switch: the prepared rows are the only way it is read.
