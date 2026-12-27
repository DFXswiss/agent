-- 20261226200100_bounded_retention: the archive of removed context chunks keeps 72 hours and the hook and read records of a session 14 days (ADR-3022)
-- requires: 20261215135002_event_contents_cleanup
-- requires: 20261214164822_narrow_archives
--
-- Two tables of the hub only grew. `hub.context_chunk_removed` takes the sealed chunks every retention of contexts
-- removes, so a retention freed nothing: the bytes moved from one table of the database, and of every dump, to another.
-- `hub.event` keeps `session.hook` (one record per hook call of a session) and `platform.read` (one per read of a
-- platform tool), which nobody reads after the session's work. This file adds the two rules and the only two ways
-- through the append-only guard that carry them out. It removes no row itself; the jobs `storage.context_archive` and
-- `storage.event_retention` (`agent_hub.storage.jobs`) call the functions.
--
-- - `hub.context_archive_expired(removed_at)`: a removed chunk is kept 72 hours, the time to notice a wrong removal.
--   `agent_hub.storage.archive.KEEP_HOURS` names the same number.
-- - `hub.prune_context_archive(chunks)` removes at most `chunks` of the oldest chunks of the archive that are expired,
--   in the order of `removed_seq`; the first one that is not expired ends it. `octet_length` of a value stored out of
--   line reads its pointer, not the value.
-- - `hub.event_expired(kind, received_at)`: the two kinds, stored more than 14 days ago
--   (`agent_hub.storage.expired.KEEP_DAYS`).
-- - `hub.prune_expired_events(events, at)` removes at most `events` of the oldest expired events, only at or below the
--   audit job's cover of their scope, so each is counted in an `event.append_batch` row first. In the same statement
--   it adds count, XOR of the seqs and bytes to `hub.event_pruned`, so the restore
--   (`agent_hub.backup.restore.verify_events`) still proves that no other event is missing. No placeholder: the views
--   that show these kinds show them as details of a turn, never as an entry of their own.
-- - `hub.refuse_change()` lets exactly these deletes through, each only while the transaction-local setting
--   `hub.prune` names it, which only the functions set and reset. Its other branches are those of
--   `20261215135002_event_contents_cleanup`.
--
-- `workvm.run` and `workvm.state` are not in the rule: the hub stores no new ones (ADR-3022), and whether the stored
-- ones go is not decided.

CREATE FUNCTION hub.context_archive_expired(p_removed_at timestamptz) RETURNS boolean
  LANGUAGE sql STABLE PARALLEL SAFE AS $$
  SELECT p_removed_at < now() - interval '72 hours'
$$;

CREATE FUNCTION hub.event_expired(p_kind text, p_received_at timestamptz) RETURNS boolean
  LANGUAGE sql STABLE PARALLEL SAFE AS $$
  SELECT p_kind IN ('session.hook', 'platform.read') AND p_received_at < now() - interval '14 days'
$$;

CREATE OR REPLACE FUNCTION hub.refuse_change() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF TG_OP = 'DELETE' AND TG_TABLE_NAME = 'event' THEN
    IF OLD.kind IN ('session.terminal', 'browser.action') AND current_setting('hub.prune', true) = OLD.kind THEN
      RETURN OLD;
    END IF;
    IF current_setting('hub.prune', true) = 'event-contents-2026-12'
       AND hub.event_contents_2026_12(OLD.kind, OLD.size, OLD.received_at) THEN
      RETURN OLD;
    END IF;
    IF current_setting('hub.prune', true) = 'event-expired' AND hub.event_expired(OLD.kind, OLD.received_at) THEN
      RETURN OLD;
    END IF;
  ELSIF TG_OP = 'DELETE' AND TG_TABLE_NAME = 'context_chunk_removed' THEN
    IF current_setting('hub.prune', true) = 'context-archive' AND hub.context_archive_expired(OLD.removed_at) THEN
      RETURN OLD;
    END IF;
  END IF;
  RAISE EXCEPTION 'append-only rows are never changed or removed' USING ERRCODE = 'P0001';
END
$$;

CREATE FUNCTION hub.prune_context_archive(p_chunks integer)
  RETURNS TABLE (pruned_chunks bigint, pruned_bytes bigint)
  LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
DECLARE
  removed_chunks bigint;
  removed_bytes bigint;
BEGIN
  PERFORM set_config('hub.prune', 'context-archive', true);
  WITH removed AS (
    DELETE FROM hub.context_chunk_removed r
     WHERE r.removed_seq IN (SELECT o.removed_seq FROM hub.context_chunk_removed o ORDER BY o.removed_seq LIMIT p_chunks)
       AND hub.context_archive_expired(r.removed_at)
    RETURNING octet_length(r.ct) AS bytes
  )
  SELECT count(*), COALESCE(sum(d.bytes), 0) INTO removed_chunks, removed_bytes FROM removed d;
  PERFORM set_config('hub.prune', '', true);
  RETURN QUERY SELECT removed_chunks, removed_bytes;
END
$$;

-- `plan_cache_mode`: the number of events is a parameter of the LIMIT, and a generic plan would expect a tenth of the
-- table and read it whole
CREATE FUNCTION hub.prune_expired_events(p_events integer, p_at timestamptz)
  RETURNS TABLE (pruned_events bigint, pruned_bytes bigint)
  LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp SET plan_cache_mode = force_custom_plan AS $$
DECLARE
  removed_events bigint;
  removed_bytes bigint;
BEGIN
  PERFORM set_config('hub.prune', 'event-expired', true);
  WITH oldest AS MATERIALIZED (
    SELECT e.scope_id, e.scope_seq
      FROM hub.event e JOIN hub.event_audit_cover c ON c.scope_id = e.scope_id AND e.scope_seq <= c.covered_seq
     WHERE e.kind IN ('session.hook', 'platform.read') AND e.received_at < now() - interval '14 days'
     ORDER BY e.received_at, e.scope_id, e.scope_seq LIMIT p_events
  ), removed AS (
    DELETE FROM hub.event e USING oldest o WHERE e.scope_id = o.scope_id AND e.scope_seq = o.scope_seq
    RETURNING e.scope_id, e.scope_seq, e.size
  ), noted AS (
    INSERT INTO hub.event_pruned AS p (scope_id, events, seq_xor, bytes, updated_at)
      SELECT r.scope_id, count(*), bit_xor(r.scope_seq), sum(r.size), p_at FROM removed r
       GROUP BY r.scope_id ORDER BY r.scope_id
      ON CONFLICT (scope_id) DO UPDATE SET events = p.events + EXCLUDED.events, seq_xor = p.seq_xor # EXCLUDED.seq_xor,
        bytes = p.bytes + EXCLUDED.bytes, updated_at = EXCLUDED.updated_at
  )
  SELECT count(*), COALESCE(sum(r.size), 0) INTO removed_events, removed_bytes FROM removed r;
  PERFORM set_config('hub.prune', '', true);
  RETURN QUERY SELECT removed_events, removed_bytes;
END
$$;

REVOKE ALL ON FUNCTION hub.context_archive_expired(timestamptz) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION hub.context_archive_expired(timestamptz) TO {writer};
REVOKE ALL ON FUNCTION hub.event_expired(text, timestamptz) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION hub.event_expired(text, timestamptz) TO {writer};
REVOKE ALL ON FUNCTION hub.prune_context_archive(integer) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION hub.prune_context_archive(integer) TO {writer};
REVOKE ALL ON FUNCTION hub.prune_expired_events(integer, timestamptz) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION hub.prune_expired_events(integer, timestamptz) TO {writer};

-- The space of the removed chunks is used again only after a vacuum, so the archive takes the thresholds of the live
-- table (`0107_context_chunk_autovacuum`); `hub.event` is vacuumed every 10,000 inserts already
-- (`20261215234412_prompt_route_start`). Storage parameters only: no rewrite, a SHARE UPDATE EXCLUSIVE lock for the
-- moment of the change.
ALTER TABLE hub.context_chunk_removed SET (
    autovacuum_vacuum_scale_factor = 0,
    autovacuum_vacuum_threshold = 100,
    toast.autovacuum_vacuum_scale_factor = 0,
    toast.autovacuum_vacuum_threshold = 100000
);