-- 20270101210000_event_retention_rules: the tool records, the stored work VM records and the operation contents a person no longer needs are kept 14 days too (ADR-3022)
-- requires: 20261226200100_bounded_retention
--
-- Three kinds of `hub.event` were kept for the lifetime of the organization although nobody reads them after the work:
-- `session.tool`, `workvm.run` (no new ones since ADR-3022) and the parameters and results of ended operations. This
-- file widens the 14 days of `session.hook` and `platform.read` to them. It removes no row itself; the job
-- `storage.event_retention` (`agent_hub.storage.expired`) calls the functions.
--
-- - `hub.event_expired(kind, received_at)`: now the four kinds `agent_hub.storage.expired.KINDS` names.
-- - `hub.operation_event_kept(kind, type)`: the operations whose sealed parameters or results are the only place of
--   something a person or the platform still reads: the texts of to-dos, notes, findings, questions and answers, and
--   the results from which a runner tells the commits, pushes and pull requests of a task
--   (`agent_runner.operations.results`).
-- - `hub.operation_event_expired(kind, ref, received_at)`: `operation.params` and `operation.result` stored more than
--   14 days ago whose operation (`ref`) is known, ended and not among the kept ones. An open operation keeps its events.
-- - `hub.event_expiry_cursor`: how far the second rule was applied, in the order the events were stored. The kept
--   events stay in the index, so without a position every pass would read them again.
-- - `hub.prune_expired_operation_events(events, at)` looks at the next `events` events after the position, removes
--   those the rule names and moves the position past all of them. It stops in front of the first event the audit job
--   has not counted yet.
-- - Both functions book what they remove in `hub.event_pruned`, so the restore still proves that nothing else is
--   missing. `hub.refuse_change()` lets exactly these deletes through; its other branches are unchanged.

CREATE OR REPLACE FUNCTION hub.event_expired(p_kind text, p_received_at timestamptz) RETURNS boolean
  LANGUAGE sql STABLE PARALLEL SAFE AS $$
  SELECT p_kind IN ('session.hook', 'platform.read', 'session.tool', 'workvm.run')
     AND p_received_at < now() - interval '14 days'
$$;

CREATE FUNCTION hub.operation_event_kept(p_kind text, p_type text) RETURNS boolean
  LANGUAGE sql IMMUTABLE PARALLEL SAFE AS $$
  SELECT p_type IN (
           'task.todo_add', 'task.todo_done', 'task.todo_drop', 'task.complete', 'task.capture', 'task.mode',
           'pull.note', 'milestone.link_pr', 'milestone.link_task', 'review.verdict', 'security.report',
           'person.request', 'human.question', 'human.approval')
      OR (p_kind = 'operation.result' AND p_type IN (
           'github.commit', 'github.rebase', 'github.push', 'github.create_pull_request'))
$$;

CREATE FUNCTION hub.operation_event_expired(p_kind text, p_ref text, p_received_at timestamptz) RETURNS boolean
  LANGUAGE sql STABLE PARALLEL SAFE AS $$
  SELECT p_kind IN ('operation.params', 'operation.result')
     AND p_received_at < now() - interval '14 days'
     AND EXISTS (
       SELECT 1 FROM hub.operation o
        WHERE o.id = CASE WHEN p_ref ~ '^[0-9a-f]{{8}}(-[0-9a-f]{{4}}){{3}}-[0-9a-f]{{12}}$' THEN p_ref::uuid END
          AND o.state IN ('rejected', 'duplicate', 'denied', 'succeeded', 'failed', 'expired')
          AND NOT hub.operation_event_kept(p_kind, o.type))
$$;

CREATE TABLE hub.event_expiry_cursor (
  id          smallint    PRIMARY KEY CHECK (id = 1),
  received_at timestamptz NOT NULL,
  scope_id    uuid        NOT NULL,
  scope_seq   bigint      NOT NULL
);
INSERT INTO hub.event_expiry_cursor (id, received_at, scope_id, scope_seq)
  VALUES (1, '-infinity', '00000000-0000-0000-0000-000000000000', 0);
REVOKE ALL ON hub.event_expiry_cursor FROM PUBLIC;
GRANT SELECT ON hub.event_expiry_cursor TO {writer};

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
    IF current_setting('hub.prune', true) = 'operation-event-expired'
       AND hub.operation_event_expired(OLD.kind, OLD.ref, OLD.received_at) THEN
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

-- The body of `20261226200100_bounded_retention` with the four kinds.
CREATE OR REPLACE FUNCTION hub.prune_expired_events(p_events integer, p_at timestamptz)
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
     WHERE e.kind IN ('session.hook', 'platform.read', 'session.tool', 'workvm.run')
       AND e.received_at < now() - interval '14 days'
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

CREATE FUNCTION hub.prune_expired_operation_events(p_events integer, p_at timestamptz)
  RETURNS TABLE (seen_events bigint, pruned_events bigint, pruned_bytes bigint)
  LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp SET plan_cache_mode = force_custom_plan AS $$
DECLARE
  place hub.event_expiry_cursor%ROWTYPE;
  seen bigint;
  removed_events bigint;
  removed_bytes bigint;
BEGIN
  SELECT * INTO STRICT place FROM hub.event_expiry_cursor WHERE id = 1 FOR UPDATE;
  PERFORM set_config('hub.prune', 'operation-event-expired', true);
  WITH next AS MATERIALIZED (
    SELECT e.received_at, e.scope_id, e.scope_seq, e.kind, e.ref
      FROM hub.event e
     WHERE e.kind IN ('operation.params', 'operation.result') AND e.received_at < now() - interval '14 days'
       AND (e.received_at, e.scope_id, e.scope_seq) > (place.received_at, place.scope_id, place.scope_seq)
     ORDER BY e.received_at, e.scope_id, e.scope_seq LIMIT p_events
  ), counted AS MATERIALIZED (
    SELECT n.*, bool_and(COALESCE(n.scope_seq <= c.covered_seq, false))
                  OVER (ORDER BY n.received_at, n.scope_id, n.scope_seq) AS covered
      FROM next n LEFT JOIN hub.event_audit_cover c ON c.scope_id = n.scope_id
  ), removed AS (
    DELETE FROM hub.event e USING counted n
     WHERE n.covered AND hub.operation_event_expired(n.kind, n.ref, n.received_at)
       AND e.scope_id = n.scope_id AND e.scope_seq = n.scope_seq
    RETURNING e.scope_id, e.scope_seq, e.size
  ), noted AS (
    INSERT INTO hub.event_pruned AS p (scope_id, events, seq_xor, bytes, updated_at)
      SELECT r.scope_id, count(*), bit_xor(r.scope_seq), sum(r.size), p_at FROM removed r
       GROUP BY r.scope_id ORDER BY r.scope_id
      ON CONFLICT (scope_id) DO UPDATE SET events = p.events + EXCLUDED.events, seq_xor = p.seq_xor # EXCLUDED.seq_xor,
        bytes = p.bytes + EXCLUDED.bytes, updated_at = EXCLUDED.updated_at
  ), moved AS (
    UPDATE hub.event_expiry_cursor c SET received_at = l.received_at, scope_id = l.scope_id, scope_seq = l.scope_seq
      FROM (SELECT n.received_at, n.scope_id, n.scope_seq FROM counted n WHERE n.covered
             ORDER BY n.received_at DESC, n.scope_id DESC, n.scope_seq DESC LIMIT 1) l
     WHERE c.id = 1
  )
  SELECT (SELECT count(*) FROM counted n WHERE n.covered), count(*), COALESCE(sum(r.size), 0)
    INTO seen, removed_events, removed_bytes FROM removed r;
  PERFORM set_config('hub.prune', '', true);
  RETURN QUERY SELECT seen, removed_events, removed_bytes;
END
$$;

REVOKE ALL ON FUNCTION hub.operation_event_kept(text, text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION hub.operation_event_kept(text, text) TO {writer};
REVOKE ALL ON FUNCTION hub.operation_event_expired(text, text, timestamptz) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION hub.operation_event_expired(text, text, timestamptz) TO {writer};
REVOKE ALL ON FUNCTION hub.prune_expired_operation_events(integer, timestamptz) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION hub.prune_expired_operation_events(integer, timestamptz) TO {writer};
