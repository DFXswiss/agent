-- 20270101170400_merge_constraints_repair_waits: the repair of the existing rows of the kept merge constraints waits for running writers (ADR-1316 D-7)
-- requires: 20270101124100_merge_constraints_dispute_told
--
-- `hub.wg_merge_constraints_state` says what the one kept row of a workgroup (`hub.wg_merge_constraints`) is worth for
-- the settings event its clients select. Migration `20270101170500_merge_constraints_kept_follow_selected` gives the
-- trigger of the kept row its rule and brings the existing rows to it. This migration lets that repair wait for running
-- writers: it locks the kept rows against writes first - the lock waits for every transaction that writes one and lets
-- no new one begin before this run commits - and then brings the existing rows to the rule with the same two
-- statements. Nothing changes for a row that is right.
--
-- Its ID lies before the one of that migration on purpose, so the lock comes first wherever both are pending: in one
-- run the function is then replaced and the rows are repaired under the lock. Where that migration is applied already,
-- this one runs alone and repairs the rows itself. In both cases the run takes the kept rows before any row of the
-- stored state, which is the order of a publication (`agent_hub.mergepolicy.constraints.publish`: the kept row, then
-- through its trigger the row of the state), so the two never wait for each other in a circle. The taking of a
-- settings event writes only the row of the state and reads the kept row without a lock the table lock refuses.
--
-- The lock is held to the end of the run and waits at most the lock timeout of the run
-- (`agent_hub.db.migrate.LOCK_TIMEOUT_MS`); reads go on.
--
-- Additive: no column, index, function or right changes. The previous hub code starts on this schema.

LOCK TABLE hub.wg_merge_constraints IN SHARE ROW EXCLUSIVE MODE;

-- stale since the kept row of the other event was written, as the trigger stores it
WITH other AS (
  SELECT s.wg_id, coalesce(c.disputed_at, c.published_at, s.since) AS since
    FROM hub.wg_merge_constraints_state s
    LEFT JOIN hub.wg_merge_constraints c ON c.wg_id = s.wg_id
    WHERE s.state <> 'stale'
      AND c.scope_seq IS DISTINCT FROM CASE WHEN s.newest_id IS NULL THEN 0 ELSE s.newest_seq END
)
UPDATE hub.wg_merge_constraints_state s
  SET state = 'stale', since = o.since, told_seq = NULL, held_since = coalesce(s.held_since, o.since),
    held_id = CASE WHEN s.held_since IS NOT NULL THEN s.held_id END
  FROM other o
  WHERE o.wg_id = s.wg_id;

-- no event selected: the number of none, and a row told of under its old number stays told
UPDATE hub.wg_merge_constraints_state s
  SET newest_seq = 0, told_seq = CASE WHEN s.told_seq = s.newest_seq THEN 0 ELSE s.told_seq END
  WHERE s.newest_id IS NULL AND s.newest_seq <> 0;
