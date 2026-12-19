-- 20261219054003_audit_summary_reads: the index of the reads of the subscription summary, for the job subscriptions.courses to find whose course it keeps
-- transaction: none
--
-- The job `subscriptions.courses` (`agent_hub.subscriptions.jobs.courses`, ADR-091 section 3c as amended 2026-12-19)
-- keeps the stored course of every user who read `GET /v1/me/subscriptions/summary` lately. The route writes nothing
-- for it: the read log (`agent_hub.http.readlog`) appends the first row of every read key within 5 minutes before the
-- answer leaves the hub, so a user who reads the page has a row `read.me.subscriptions.summary` with the result `ok`
-- (its actor is the user: the route takes only a user) at least every 5 minutes. `course.READERS` reads the users of
-- those rows since a time. No index fitted it: `audit_actor_at` holds the rows of one actor, and the other indexes of
-- `hub.audit` hold other columns first. `audit_summary_reads` holds exactly those rows by time, with their actor, so
-- the read is an index-only scan of the rows of the last minutes.
--
-- `CREATE INDEX CONCURRENTLY` does not block the writers of the table and cannot run in a transaction block:
-- `agent-hub migrate` runs this file after the transaction of the other pending files, one statement at a time
-- (`agent_hub.db.migrate`). An interrupted build leaves an invalid index and the version unrecorded; the next run drops
-- the index and builds it again. An index holds no data of its own: dropping one removes no row (KONZEPT E-66).

DROP INDEX CONCURRENTLY IF EXISTS hub.audit_summary_reads;
CREATE INDEX CONCURRENTLY audit_summary_reads ON hub.audit (at) INCLUDE (actor_id)
  WHERE action = 'read.me.subscriptions.summary' AND result = 'ok';
