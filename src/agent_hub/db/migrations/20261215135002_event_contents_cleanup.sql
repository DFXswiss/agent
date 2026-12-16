-- 20261215135002_event_contents_cleanup: the stored event contents of before 2026-12-14 above today's cap of their kind can be removed, each with a placeholder record (owner decision of 2026-12-15; ADR-111)
--
-- The owner's decision of 2026-12-15, verbatim: „Event-Inhalte: Alle Events der Arten session.tool, operation.result,
-- workvm.run und session.file, die vor dem 14.12.2026 00:00 UTC gespeichert wurden und grösser sind als die heutige
-- Kürzungsgrenze ihrer Art, werden gelöscht – bei allen Tasks, auch laufenden (Owner: 'Alles vor dem 14.12.').
-- Umsetzung als Aufräum-Klasse des Hubs (storage-cleanup, mit Probelauf/dry run), keine Ad-hoc-SQL; die Lücke im
-- Task-Verlauf soll im Web als 'Eintrag entfernt (Aufräumen 2026-12)' erkennbar sein statt still zu fehlen, soweit das
-- ohne Signaturbruch der verbleibenden Events geht.“
--
-- Nothing here removes a row. The class `event-contents-2026-12` of `agent-hub storage-cleanup`
-- (`agent_hub.storage.contents`) removes them, by hand and only with `--apply --class event-contents-2026-12`, through
-- `hub.prune_event_contents`, the way `hub.prune_terminal` (0051_storage_bounds) removes terminal output:
--
-- - `hub.event_contents_2026_12(kind, size, received_at)` is the owner's rule in the database: one of the four kinds,
--   stored (`received_at`) before 2026-12-14 00:00 UTC, and a sealed content (`size`, the bytes of `ct`) above 8192
--   bytes, the class's reading of today's cap for all four kinds (`agent_hub.storage.contents.CAP_BYTES`, ADR-111
--   addendum 2026-12-15 on event contents; a reading, not a cap the runner applies in bytes). Whoever calls the
--   function, nothing else leaves `hub.event`.
-- - `hub.prune_event_contents(scope, seqs, at)` (owner's rights, fixed search path) removes the named events of one
--   scope that the rule names and, for the kinds the audit job summarised when these events were stored (before
--   2026-12-14: `session.tool` and `session.file`; the other two kinds had an `event.append` row each), only at or
--   below the audit job's cover, so every removed event is counted in an `event.append_batch` row first. In the same statement it writes one row per removed event into
--   `hub.event_removed` and adds count, XOR of the seqs and bytes to `hub.event_pruned`, so the restore
--   (`agent_hub.backup.restore.verify_events`) still proves that no other event is missing.
-- - `hub.refuse_change()` lets exactly that delete through: a DELETE of a `hub.event` row the rule names while the
--   transaction-local setting `hub.prune` is `event-contents-2026-12`, which only the function sets (and resets).
--   Every other change of an append-only row is refused as before; its other branches are those of 0051.
--
-- `hub.event_removed` is the placeholder: per removed event its scope and seq, its ID and the plaintext header facts
-- the hub stored beside the sealed content anyway (organization, workgroup, task, session, author, kind, `ts`), its
-- size and times, and the reason `cleanup-2026-12`. No content, no signature. The web shows it as „Eintrag entfernt
-- (Aufräumen 2026-12)“ where the event stood (`GET /v1/scopes/{scope_id}/removed-events`). Every kept event keeps its
-- signature: an event signs only its own header and ciphertext, and no event refers to the bytes of another
-- (04-crypto.md section 4.3), so removing one changes nothing another proves. The table is append-only like the
-- event table: only the function writes it, the writer reads it.

CREATE FUNCTION hub.event_contents_2026_12(p_kind text, p_size integer, p_received_at timestamptz) RETURNS boolean
  LANGUAGE sql IMMUTABLE PARALLEL SAFE AS $$
  SELECT p_kind IN ('session.tool', 'operation.result', 'workvm.run', 'session.file')
    AND p_received_at < timestamptz '2026-12-14 00:00:00+00'
    AND p_size > 8192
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
  END IF;
  RAISE EXCEPTION 'append-only rows are never changed or removed' USING ERRCODE = 'P0001';
END
$$;

CREATE TABLE hub.event_removed (
  scope_id    uuid        NOT NULL,
  scope_seq   bigint      NOT NULL CHECK (scope_seq >= 1),
  id          uuid        NOT NULL,
  org_id      uuid        NOT NULL,
  wg_id       uuid        NULL,
  task_id     uuid        NULL,
  session_id  uuid        NULL,
  author_id   uuid        NOT NULL,
  kind        text        NOT NULL,
  ts          timestamptz NOT NULL,
  size        integer     NOT NULL CHECK (size >= 0),
  received_at timestamptz NOT NULL,
  reason      text        NOT NULL CHECK (reason = 'cleanup-2026-12'),
  removed_at  timestamptz NOT NULL,
  PRIMARY KEY (scope_id, scope_seq)
);

-- the placeholders of a task, newest first (the web's chat of a task)
CREATE INDEX event_removed_task ON hub.event_removed (task_id, scope_seq) WHERE task_id IS NOT NULL;

CREATE TRIGGER event_removed_no_change BEFORE UPDATE OR DELETE ON hub.event_removed
  FOR EACH ROW EXECUTE FUNCTION hub.refuse_change();
CREATE TRIGGER event_removed_no_truncate BEFORE TRUNCATE ON hub.event_removed
  FOR EACH STATEMENT EXECUTE FUNCTION hub.refuse_change();
ALTER TABLE hub.event_removed ENABLE ALWAYS TRIGGER event_removed_no_change;
ALTER TABLE hub.event_removed ENABLE ALWAYS TRIGGER event_removed_no_truncate;

CREATE FUNCTION hub.prune_event_contents(p_scope uuid, p_seqs bigint[], p_at timestamptz)
  RETURNS TABLE (pruned_events bigint, pruned_bytes bigint)
  LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
DECLARE
  covered bigint;
  removed_events bigint;
  removed_bytes bigint;
  removed_xor bigint;
BEGIN
  SELECT c.covered_seq INTO covered FROM hub.event_audit_cover c WHERE c.scope_id = p_scope;
  PERFORM set_config('hub.prune', 'event-contents-2026-12', true);
  WITH removed AS (
    DELETE FROM hub.event e
     WHERE e.scope_id = p_scope AND e.scope_seq = ANY (p_seqs)
       AND hub.event_contents_2026_12(e.kind, e.size, e.received_at)
       AND (e.kind NOT IN ('session.tool', 'session.file') OR e.scope_seq <= COALESCE(covered, 0))
    RETURNING e.scope_id, e.scope_seq, e.id, e.org_id, e.wg_id, e.task_id, e.session_id, e.author_id, e.kind, e.ts,
      e.size, e.received_at
  ), noted AS (
    INSERT INTO hub.event_removed (scope_id, scope_seq, id, org_id, wg_id, task_id, session_id, author_id, kind, ts,
      size, received_at, reason, removed_at)
    SELECT r.scope_id, r.scope_seq, r.id, r.org_id, r.wg_id, r.task_id, r.session_id, r.author_id, r.kind, r.ts, r.size,
      r.received_at, 'cleanup-2026-12', p_at FROM removed r
    RETURNING scope_seq, size
  )
  SELECT count(*), COALESCE(sum(n.size), 0), COALESCE(bit_xor(n.scope_seq), 0)
    INTO removed_events, removed_bytes, removed_xor FROM noted n;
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

-- No new index on `hub.event`: the class finds its events in one read of `hub.event` and removes them by the
-- primary key, so the migration does not lock `hub.event` for an index build.

REVOKE ALL ON FUNCTION hub.event_contents_2026_12(text, integer, timestamptz) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION hub.event_contents_2026_12(text, integer, timestamptz) TO {writer};
REVOKE ALL ON FUNCTION hub.prune_event_contents(uuid, bigint[], timestamptz) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION hub.prune_event_contents(uuid, bigint[], timestamptz) TO {writer};
-- only the function writes the placeholders; the writer reads them (the route of the web)
REVOKE ALL ON hub.event_removed FROM PUBLIC;
GRANT SELECT ON hub.event_removed TO {writer};
