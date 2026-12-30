-- 20261230142718_operation_verdict: the review verdicts of a session by the time of their decision (#4537, ADR-1191)
-- transaction: none
--
-- The words of a review's to-do stand in the sealed parameters of the `review.verdict` that gave the review record. The
-- record names no operation, but the hub decides the verdict at the very time it gives the record (`decided_at` is the
-- record's `at`), so a task's to-do list finds it by its session and that time (`agent_hub.records.store.REVIEW_TEXTS`).
-- No index holds the decision: `operation_session` orders a session's operations by the time its device asked, so the
-- read walked them back from the record and had to stop somewhere, and a verdict behind that bound was never found.
-- This partial index holds the verdicts alone, so each record is one probe.
--
-- `CREATE INDEX CONCURRENTLY` does not block the writers of hub.operation while it reads it and cannot run in a
-- transaction block. `agent-hub migrate` runs this file after the transaction of the other pending files, one statement
-- at a time, and a rerun after an interruption runs every statement again, so the drop at the start removes only an
-- invalid or complete `operation_verdict`. An index holds no data of its own: dropping one removes no row (KONZEPT
-- E-66). Additive: the previous hub code neither reads nor needs it.

DROP INDEX CONCURRENTLY IF EXISTS hub.operation_verdict;
CREATE INDEX CONCURRENTLY operation_verdict ON hub.operation (session_id, decided_at, id)
  WHERE type = 'review.verdict';
