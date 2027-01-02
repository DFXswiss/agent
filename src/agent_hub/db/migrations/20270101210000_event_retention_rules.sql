-- 20270101210000_event_retention_rules: the tool records and the operation contents a person no longer needs are kept 14 days too (ADR-3022)
-- requires: 20261226200100_bounded_retention
--
-- One more kind of `hub.event` goes after the 14 days of `session.hook` and `platform.read`: `session.tool`. Of the
-- sealed parameters and results of ended operations only those go that this file names; everything else stays, also
-- every operation type added later.
-- This file removes no row itself; the job `storage.event_retention` (`agent_hub.storage.expired`) calls the function.
--
-- - `hub.event_expired(kind, received_at)`: now the three kinds `agent_hub.storage.expired.KINDS` names.
-- - `hub.operation_event_deletable(kind, type)`: the list. A type is on it only when every reader of its contents does
--   without them after 14 days (ADR-3022 point 7). The reads of GitHub, of the to-dos and of the notes lose both
--   events: what they read stands at its source. `dfx.debug` and `loki.query` lose the result only, the question
--   stays.
-- - `hub.operation_event_expired(kind, ref, received_at)`: a listed event whose operation (`ref`) is known and ended
--   more than 14 days ago, at most an hour after its last event was stored; that is the result, or the parameters of an
--   operation without one. An open operation keeps its events, and one that ended later than that hour keeps them for
--   good. So what goes does not depend on when a pass looks at it.
-- - `hub.contents_removed`: what is no longer stored, written with the removal. Per operation `parts` names which of
--   its two events went and `at` when; per task and per session `parts` is `tool` and `at` the time of the newest tool
--   record that went. The pages read this row, and the job tells the open ones.
-- - `hub.event_expiry_cursor`: how far the events were looked at, in the order they were stored. What is kept is looked
--   at once.
-- - `hub.prune_events_onward(events, at)` looks at the next `events` events of any kind after the position, removes
--   those one of the two rules names and moves the position past all of them. Parameters and result of an operation go
--   in one statement or stay: with one of them it looks at the other, which for the parameters of an operation that ran
--   for long lie behind the position when the result is reached, and removes neither while the rule or the audit job
--   holds one back. An event is looked at an hour after its 14 days, because an operation ends a moment after
--   its result is stored. It stops in front of the first event the audit job has not counted yet. It reads
--   `event_received`, which exists since the first migration, so no index is built for it.
-- - It books what it removes in `hub.event_pruned`, so the restore still proves that nothing else is missing, and
--   returns the rows of `hub.contents_removed` it wrote (`told`).
--   `hub.refuse_change()` lets exactly these deletes through; its other branches are unchanged.
--
-- `hub.prune_expired_events` (`20261226200100_bounded_retention`) goes on removing `session.hook` and `platform.read`
-- through its own index.

CREATE OR REPLACE FUNCTION hub.event_expired(p_kind text, p_received_at timestamptz) RETURNS boolean
  LANGUAGE sql STABLE PARALLEL SAFE AS $$
  SELECT p_kind IN ('session.hook', 'platform.read', 'session.tool')
     AND p_received_at < now() - interval '14 days'
$$;

CREATE FUNCTION hub.operation_event_deletable(p_kind text, p_type text) RETURNS boolean
  LANGUAGE sql IMMUTABLE PARALLEL SAFE AS $$
  SELECT (p_kind IN ('operation.params', 'operation.result') AND p_type IN (
           'github.bundle', 'github.checkout', 'github.get_checks', 'github.get_issue', 'github.get_job_logs',
           'github.get_pull_request', 'github.list_commits', 'github.list_identities', 'github.list_issues',
           'github.list_pull_requests', 'github.list_repositories', 'github.list_reviews', 'github.merge_base',
           'pull.note_list', 'task.todo_list'))
      OR (p_kind = 'operation.result' AND p_type IN ('dfx.debug', 'loki.query'))
$$;

CREATE FUNCTION hub.operation_event_expired(p_kind text, p_ref text, p_received_at timestamptz) RETURNS boolean
  LANGUAGE sql STABLE PARALLEL SAFE AS $$
  SELECT p_kind IN ('operation.params', 'operation.result')
     AND p_received_at < now() - interval '14 days'
     AND EXISTS (
       SELECT 1 FROM hub.operation o
        WHERE o.id = CASE WHEN p_ref ~ '^[0-9a-f]{{8}}(-[0-9a-f]{{4}}){{3}}-[0-9a-f]{{12}}$' THEN p_ref::uuid END
          AND o.state IN ('rejected', 'duplicate', 'denied', 'succeeded', 'failed', 'expired')
          AND COALESCE(o.finished_at, o.decided_at, o.created_at) < now() - interval '14 days'
          AND (COALESCE(o.finished_at, o.decided_at, o.created_at) <= p_received_at + interval '1 hour'
            OR (p_kind = 'operation.params' AND o.result_event_id IS NOT NULL))
          AND hub.operation_event_deletable(p_kind, o.type))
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

CREATE TABLE hub.contents_removed (
  id     uuid        PRIMARY KEY,
  org_id uuid        NOT NULL,
  wg_id  uuid        NULL,
  parts  text[]      NOT NULL CHECK (parts <@ ARRAY['params', 'result'] OR parts = ARRAY['tool']),
  at     timestamptz NOT NULL
);
REVOKE ALL ON hub.contents_removed FROM PUBLIC;
GRANT SELECT ON hub.contents_removed TO {writer};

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
    IF current_setting('hub.prune', true) = 'event-onward'
       AND (hub.event_expired(OLD.kind, OLD.received_at)
         OR hub.operation_event_expired(OLD.kind, OLD.ref, OLD.received_at)) THEN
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

CREATE FUNCTION hub.prune_events_onward(p_events integer, p_at timestamptz)
  RETURNS TABLE (seen_events bigint, pruned_events bigint, pruned_bytes bigint, told jsonb)
  LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp SET plan_cache_mode = force_custom_plan AS $$
DECLARE
  place hub.event_expiry_cursor%ROWTYPE;
  seen bigint;
  removed_events bigint;
  removed_bytes bigint;
  written jsonb;
BEGIN
  SELECT * INTO STRICT place FROM hub.event_expiry_cursor WHERE id = 1 FOR UPDATE;
  PERFORM set_config('hub.prune', 'event-onward', true);
  WITH next AS MATERIALIZED (
    SELECT e.received_at, e.scope_id, e.scope_seq, e.id, e.kind, e.ref
      FROM hub.event e
     WHERE e.received_at >= place.received_at AND e.received_at < now() - interval '14 days 1 hour'
       AND (e.received_at, e.scope_id, e.scope_seq) > (place.received_at, place.scope_id, place.scope_seq)
     ORDER BY e.received_at, e.scope_id, e.scope_seq LIMIT p_events
  ), counted AS MATERIALIZED (
    SELECT n.*, bool_and(COALESCE(n.scope_seq <= c.covered_seq, false))
                  OVER (ORDER BY n.received_at, n.scope_id, n.scope_seq) AS covered
      FROM next n LEFT JOIN hub.event_audit_cover c ON c.scope_id = n.scope_id
  ), ended AS MATERIALIZED (
    SELECT o.id AS operation_id, o.type, n.id, o.params_event_id, o.result_event_id
      FROM counted n
      JOIN hub.operation o
        ON o.id = CASE WHEN n.ref ~ '^[0-9a-f]{{8}}(-[0-9a-f]{{4}}){{3}}-[0-9a-f]{{12}}$' THEN n.ref::uuid END
     WHERE n.covered AND hub.operation_event_expired(n.kind, n.ref, n.received_at)
  ), content AS MATERIALIZED (
    SELECT o.operation_id, e.scope_id, e.scope_seq,
           COALESCE(e.scope_seq <= c.covered_seq, false)
             AND hub.operation_event_expired(e.kind, e.ref, e.received_at) AS free
      FROM ended o CROSS JOIN LATERAL unnest(ARRAY[o.id, o.params_event_id, o.result_event_id]) AS named(id)
      JOIN hub.event e ON e.id = named.id
      LEFT JOIN hub.event_audit_cover c ON c.scope_id = e.scope_id
     WHERE hub.operation_event_deletable(e.kind, o.type)
  ), going AS MATERIALIZED (
    SELECT n.scope_id, n.scope_seq FROM counted n
     WHERE n.covered AND hub.event_expired(n.kind, n.received_at)
    UNION
    SELECT p.scope_id, p.scope_seq FROM content p
     WHERE NOT EXISTS (SELECT 1 FROM content held WHERE held.operation_id = p.operation_id AND NOT held.free)
  ), removed AS (
    DELETE FROM hub.event e USING going g
     WHERE e.scope_id = g.scope_id AND e.scope_seq = g.scope_seq
    RETURNING e.scope_id, e.scope_seq, e.size, e.org_id, e.wg_id, e.task_id, e.session_id, e.kind, e.ref, e.received_at
  ), noted AS (
    INSERT INTO hub.event_pruned AS p (scope_id, events, seq_xor, bytes, updated_at)
      SELECT r.scope_id, count(*), bit_xor(r.scope_seq), sum(r.size), p_at FROM removed r
       GROUP BY r.scope_id ORDER BY r.scope_id
      ON CONFLICT (scope_id) DO UPDATE SET events = p.events + EXCLUDED.events, seq_xor = p.seq_xor # EXCLUDED.seq_xor,
        bytes = p.bytes + EXCLUDED.bytes, updated_at = EXCLUDED.updated_at
  ), lost AS (
    SELECT r.ref::uuid AS id, r.org_id, r.wg_id, substr(r.kind, length('operation.') + 1) AS part, p_at AS at
      FROM removed r WHERE r.kind IN ('operation.params', 'operation.result')
    UNION ALL
    SELECT named.id, r.org_id, r.wg_id, 'tool', r.received_at
      FROM removed r CROSS JOIN LATERAL (VALUES (r.task_id), (r.session_id)) AS named(id)
     WHERE r.kind = 'session.tool' AND named.id IS NOT NULL
  ), said AS (
    INSERT INTO hub.contents_removed AS k (id, org_id, wg_id, parts, at)
      SELECT l.id, (array_agg(l.org_id))[1], (array_agg(l.wg_id))[1], array_agg(DISTINCT l.part ORDER BY l.part),
             max(l.at)
        FROM lost l GROUP BY l.id ORDER BY l.id
      ON CONFLICT (id) DO UPDATE SET at = GREATEST(k.at, EXCLUDED.at),
        parts = ARRAY(SELECT DISTINCT both_of.part FROM unnest(k.parts || EXCLUDED.parts) AS both_of(part) ORDER BY 1)
    RETURNING k.id, k.org_id, k.wg_id, k.parts, k.at
  ), moved AS (
    UPDATE hub.event_expiry_cursor c SET received_at = l.received_at, scope_id = l.scope_id, scope_seq = l.scope_seq
      FROM (SELECT n.received_at, n.scope_id, n.scope_seq FROM counted n WHERE n.covered
             ORDER BY n.received_at DESC, n.scope_id DESC, n.scope_seq DESC LIMIT 1) l
     WHERE c.id = 1
  )
  SELECT (SELECT count(*) FROM counted n WHERE n.covered), count(*), COALESCE(sum(r.size), 0),
         (SELECT COALESCE(jsonb_agg(to_jsonb(s) ORDER BY s.id), '[]'::jsonb) FROM said s)
    INTO seen, removed_events, removed_bytes, written FROM removed r;
  PERFORM set_config('hub.prune', '', true);
  RETURN QUERY SELECT seen, removed_events, removed_bytes, written;
END
$$;

REVOKE ALL ON FUNCTION hub.operation_event_deletable(text, text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION hub.operation_event_deletable(text, text) TO {writer};
REVOKE ALL ON FUNCTION hub.operation_event_expired(text, text, timestamptz) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION hub.operation_event_expired(text, text, timestamptz) TO {writer};
REVOKE ALL ON FUNCTION hub.prune_events_onward(integer, timestamptz) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION hub.prune_events_onward(integer, timestamptz) TO {writer};
