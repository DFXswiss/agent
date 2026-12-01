-- 0050_storage_bounds: the terminal recording is kept only while it is watched (HOT-37, ADR-111 section 2;
-- 02-data-model.md sections 1.2 and 2.3). The number is provisional (HOT-37 part 2).
--
-- `session.terminal` events are a session's live screen. The job `storage.terminal_retention` keeps a window of the
-- newest ones while the session lives and removes all of them an hour after it ended, through `hub.prune_terminal`,
-- the only way out of the append-only table `hub.event`. The function runs with the owner's rights (the writer holds
-- no DELETE on `hub.event`) and removes nothing but `session.terminal` rows of one scope that the audit job has
-- already summarised (`scope_seq` at or below the scope's `event_audit_cover.covered_seq`, ADR-063 section 4) - the
-- database itself checks it, whoever calls the function. In the same statement it adds what it removed to
-- `hub.event_pruned`: per scope the number of removed events, the XOR of their `scope_seq` and their bytes. A verifier
-- (restore, `agent_hub.backup.restore.verify_events`) still proves that no other event is missing: the kept
-- `scope_seq` of a scope plus the pruned count make up its head, and the XOR of every seq from 1 to the head equals the
-- XOR of the kept ones and the pruned XOR. Every kept event keeps its signature; nothing is changed, only removed.
--
-- `hub.refuse_change()` lets exactly that delete through: a DELETE of a `hub.event` row of kind `session.terminal`
-- while the transaction-local setting `hub.prune` names that kind, which only `hub.prune_terminal` sets (and resets).
-- Every other change of an append-only row is refused as before.

CREATE OR REPLACE FUNCTION hub.refuse_change() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF TG_OP = 'DELETE' AND TG_TABLE_NAME = 'event' THEN
    IF OLD.kind = 'session.terminal' AND current_setting('hub.prune', true) = 'session.terminal' THEN
      RETURN OLD;
    END IF;
  END IF;
  RAISE EXCEPTION 'append-only rows are never changed or removed' USING ERRCODE = 'P0001';
END
$$;

CREATE TABLE hub.event_pruned (
  scope_id   uuid        PRIMARY KEY,
  events     bigint      NOT NULL CHECK (events >= 0),
  seq_xor    bigint      NOT NULL,
  bytes      bigint      NOT NULL CHECK (bytes >= 0),
  updated_at timestamptz NOT NULL
);

CREATE FUNCTION hub.prune_terminal(p_scope uuid, p_seqs bigint[], p_at timestamptz)
  RETURNS TABLE (pruned_events bigint, pruned_bytes bigint)
  LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
DECLARE
  removed_events bigint;
  removed_bytes bigint;
  removed_xor bigint;
BEGIN
  PERFORM set_config('hub.prune', 'session.terminal', true);
  WITH removed AS (
    DELETE FROM hub.event e WHERE e.scope_id = p_scope AND e.scope_seq = ANY (p_seqs) AND e.kind = 'session.terminal'
      AND e.scope_seq <= COALESCE((SELECT c.covered_seq FROM hub.event_audit_cover c WHERE c.scope_id = p_scope), 0)
    RETURNING e.scope_seq, e.size
  )
  SELECT count(*), COALESCE(sum(r.size), 0), COALESCE(bit_xor(r.scope_seq), 0)
    INTO removed_events, removed_bytes, removed_xor FROM removed r;
  PERFORM set_config('hub.prune', '', true);
  IF removed_events > 0 THEN
    INSERT INTO hub.event_pruned AS p (scope_id, events, seq_xor, bytes, updated_at)
      VALUES (p_scope, removed_events, removed_xor, removed_bytes, p_at)
      ON CONFLICT (scope_id) DO UPDATE SET events = p.events + EXCLUDED.events, seq_xor = p.seq_xor # EXCLUDED.seq_xor,
        bytes = p.bytes + EXCLUDED.bytes, updated_at = EXCLUDED.updated_at;
  END IF;
  RETURN QUERY SELECT removed_events, removed_bytes;
END
$$;

-- No new index: the job reads a session's terminal output by `event_session_kind (session_id, kind, scope_seq)`, so
-- the migration does not lock `hub.event` for an index build.

REVOKE ALL ON FUNCTION hub.prune_terminal(uuid, bigint[], timestamptz) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION hub.prune_terminal(uuid, bigint[], timestamptz) TO {writer};
-- The writer may lock the table like every other one it can change (`agent-hub rebuild-projections`), never remove a
-- row: the counts only grow (like `event_audit_cover`).
REVOKE ALL ON hub.event_pruned FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.event_pruned TO {writer};
