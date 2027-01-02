-- 20270101210100_audit_read_wait_retention: a read row that has its place in the audit chain leaves the waiting table a day later (ADR-3022)
-- requires: 20261218173012_audit_read_wait
--
-- `hub.audit_read_wait` holds the audit row of a read or a write while another transaction holds the audit lock. Once
-- the sweeper appended it to `hub.audit`, `chained_seq` names its place there and the waiting row is a second copy of
-- it, which nobody reads; the table kept every one. The job `storage.audit_wait_retention`
-- (`agent_hub.storage.auditwait`) removes a chained row once a row read a day after it has its place too. A row that
-- still waits is never removed: it is the only record of its read.
--
-- - `hub.audit_read_wait_expired(chained_seq, at)` is the rule. The day runs to the time of the row chained last, not to
--   the clock: a waiting `audit.repeat` row names its first row by its `id` here (`first_wait`), and the rows are
--   chained in the order of their `id`. So while the queue is behind, a first row stays until its repeat row, written
--   at the end of its window, had its turn.
-- - `hub.prune_audit_read_wait(rows)` removes the expired ones among the `rows` chained rows with the lowest places in
--   the chain. Rows that still wait have no place there, so however many of them are the oldest, they hold up nothing.
-- - `hub.audit_read_wait_kept()` lets exactly these deletes through, only while the transaction-local setting
--   `hub.prune` names them, which only the function sets and resets. Its other rules are unchanged.
--
-- The writer still has no DELETE grant.

CREATE FUNCTION hub.audit_read_wait_expired(p_chained_seq bigint, p_at timestamptz) RETURNS boolean
  LANGUAGE sql STABLE PARALLEL SAFE AS $$
  SELECT p_chained_seq IS NOT NULL AND p_at < (
    SELECT w.at - interval '1 day' FROM hub.audit_read_wait w
     WHERE w.chained_seq IS NOT NULL ORDER BY w.chained_seq DESC LIMIT 1)
$$;

CREATE OR REPLACE FUNCTION hub.audit_read_wait_kept() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF TG_OP = 'DELETE' AND current_setting('hub.prune', true) = 'audit-read-wait'
     AND hub.audit_read_wait_expired(OLD.chained_seq, OLD.at) THEN
    RETURN OLD;
  END IF;
  IF TG_OP <> 'UPDATE' THEN
    RAISE EXCEPTION 'a waiting read row is never removed' USING ERRCODE = 'P0001';
  END IF;
  IF OLD.chained_seq IS NOT NULL OR NEW.chained_seq IS NULL
     OR (to_jsonb(NEW) - 'chained_seq') IS DISTINCT FROM (to_jsonb(OLD) - 'chained_seq') THEN
    RAISE EXCEPTION 'only the chain place of a waiting read row is set, once' USING ERRCODE = 'P0001';
  END IF;
  RETURN NEW;
END $$;

-- `plan_cache_mode`: see `hub.prune_expired_events` (20261226200100_bounded_retention)
CREATE FUNCTION hub.prune_audit_read_wait(p_rows integer) RETURNS bigint
  LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp SET plan_cache_mode = force_custom_plan AS $$
DECLARE
  removed_rows bigint;
BEGIN
  PERFORM set_config('hub.prune', 'audit-read-wait', true);
  DELETE FROM hub.audit_read_wait w
   WHERE w.id = ANY (ARRAY(
     SELECT o.id FROM hub.audit_read_wait o WHERE o.chained_seq IS NOT NULL ORDER BY o.chained_seq LIMIT p_rows))
     AND hub.audit_read_wait_expired(w.chained_seq, w.at);
  GET DIAGNOSTICS removed_rows = ROW_COUNT;
  PERFORM set_config('hub.prune', '', true);
  RETURN removed_rows;
END
$$;

REVOKE ALL ON FUNCTION hub.audit_read_wait_expired(bigint, timestamptz) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION hub.audit_read_wait_expired(bigint, timestamptz) TO {writer};
REVOKE ALL ON FUNCTION hub.prune_audit_read_wait(integer) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION hub.prune_audit_read_wait(integer) TO {writer};

-- The space of the removed rows is used again only after a vacuum; the default waits for a fifth of the table.
ALTER TABLE hub.audit_read_wait SET (autovacuum_vacuum_scale_factor = 0, autovacuum_vacuum_threshold = 50000);
