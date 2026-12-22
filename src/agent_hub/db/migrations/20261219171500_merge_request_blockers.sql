-- 20261219171500_merge_request_blockers: every rule that blocked a refused merge request (ADR-1822)
-- requires: 20261219035921_merge_request_enqueued
--
-- A refused request names one `reason`, the first failed check (ADR-1660 section 4). A person who asked the hub to merge
-- (`agent-platform pr merge`) is told every condition that blocks the head, one line each, so `blockers` keeps the codes
-- of every failing rule of the assessment in its order (`agent_hub.mergepolicy.engine.HubAssessor`), or the one reason
-- of a check that failed before the assessment. Codes only, never a name, a path or a text (02-data-model.md section
-- 2.9): at most 20 codes of `[a-z0-9_]`. Null for a request that was not refused, and for one refused before this
-- column. Additive: the previous hub code neither reads nor writes it.

ALTER TABLE hub.merge_request ADD COLUMN blockers text[];
ALTER TABLE hub.merge_request ADD CONSTRAINT merge_request_blockers CHECK (
  blockers IS NULL OR (
    cardinality(blockers) BETWEEN 1 AND 20
    AND array_to_string(blockers, ',') ~ '^[a-z][a-z0-9_]{0,39}(,[a-z][a-z0-9_]{0,39})*$'
    AND state = 'refused'
  )
) NOT VALID;
ALTER TABLE hub.merge_request VALIDATE CONSTRAINT merge_request_blockers;
