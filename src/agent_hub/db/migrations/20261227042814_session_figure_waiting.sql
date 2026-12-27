-- 20261227042814_session_figure_waiting: the changes of a session wait for the fold until its row is there
-- requires: 20261226190500_session_figure_identity
--
-- The figures of a session that is deleted and inserted again (20261226190500_session_figure_identity) could miss a
-- change. The insert reads the counters, charges and operations of its own snapshot; a change another transaction
-- commits after it leaves a delta row, and a step of the job that ran before the insert committed did not see the
-- session's row, so it deleted that delta row and added it to nothing. No code of the hub deletes a session or inserts
-- one again today; the figures equal their tables all the same.
--
-- * `hub.session_figure_fold` takes only the changes of sessions whose row it sees. The others wait: until the insert
--   commits, which deletes those it has read itself, or for good when no such session comes. The hub deletes no
--   session, so none waits for good today.
-- * `hub.session_figure_session` takes the job's advisory lock before it removes a session's row, when a session is
--   deleted or takes another ID: a step of the job never adds changes to a row that goes meanwhile. Only these two
--   writes wait for a step, and a step that finds the lock held gives way as before.
--
-- The two functions alone change, no stored row does. The previous hub code runs on this schema unchanged.

CREATE OR REPLACE FUNCTION hub.session_figure_fold(p_rows integer) RETURNS integer
  LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
DECLARE
  folded integer;
BEGIN
  IF NOT pg_try_advisory_xact_lock(hashtextextended('hub.session_figure_fold', 0)) THEN
    RETURN -1;
  END IF;
  WITH moved AS (DELETE FROM hub.session_figure_delta d
      WHERE d.id IN (SELECT n.id FROM hub.session_figure_delta n
        WHERE EXISTS (SELECT FROM hub.session_figure f WHERE f.session_id = n.session_id)
        ORDER BY n.id LIMIT p_rows)
      RETURNING d.session_id, d.requests, d.input_tokens, d.output_tokens, d.cache_read_tokens, d.cache_write_tokens,
        d.cost_micro_usd, d.charged_micro_usd, d.ended_ms, d.operations, d.failed_operations),
    summed AS (SELECT m.session_id, sum(m.requests) AS requests, sum(m.input_tokens) AS input_tokens,
        sum(m.output_tokens) AS output_tokens, sum(m.cache_read_tokens) AS cache_read_tokens,
        sum(m.cache_write_tokens) AS cache_write_tokens, sum(m.cost_micro_usd) AS cost_micro_usd,
        sum(m.charged_micro_usd) AS charged_micro_usd, sum(m.ended_ms) AS ended_ms, sum(m.operations) AS operations,
        sum(m.failed_operations) AS failed_operations
      FROM moved m GROUP BY 1),
    written AS (UPDATE hub.session_figure f SET requests = f.requests + s.requests,
        input_tokens = f.input_tokens + s.input_tokens, output_tokens = f.output_tokens + s.output_tokens,
        cache_read_tokens = f.cache_read_tokens + s.cache_read_tokens,
        cache_write_tokens = f.cache_write_tokens + s.cache_write_tokens,
        cost_micro_usd = f.cost_micro_usd + s.cost_micro_usd,
        charged_micro_usd = f.charged_micro_usd + s.charged_micro_usd, ended_ms = f.ended_ms + s.ended_ms,
        operations = f.operations + s.operations, failed_operations = f.failed_operations + s.failed_operations
      FROM summed s WHERE f.session_id = s.session_id)
  SELECT count(*) INTO folded FROM moved;
  RETURN folded;
END
$$;

CREATE OR REPLACE FUNCTION hub.session_figure_session() RETURNS trigger
  LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
BEGIN
  IF TG_OP = 'UPDATE' AND OLD.id = NEW.id THEN
    IF (NEW.wg_id, NEW.task_id, NEW.created_at) IS DISTINCT FROM (OLD.wg_id, OLD.task_id, OLD.created_at) THEN
      UPDATE hub.session_figure SET wg_id = NEW.wg_id, task_id = NEW.task_id, started_at = NEW.created_at
        WHERE session_id = NEW.id;
    END IF;
    INSERT INTO hub.session_figure_delta (session_id, ended_ms)
      SELECT NEW.id, d.ms FROM (SELECT
          COALESCE((extract(epoch FROM NEW.ended_at - NEW.created_at) * 1000)::bigint, 0)
          - COALESCE((extract(epoch FROM OLD.ended_at - OLD.created_at) * 1000)::bigint, 0) AS ms) d
      WHERE d.ms <> 0;
    RETURN NULL;
  END IF;
  IF TG_OP <> 'INSERT' THEN
    PERFORM pg_advisory_xact_lock(hashtextextended('hub.session_figure_fold', 0));
    DELETE FROM hub.session_figure WHERE session_id = OLD.id;
  END IF;
  IF TG_OP <> 'DELETE' THEN
    WITH counted AS (DELETE FROM hub.session_figure_delta d WHERE d.session_id = NEW.id)
    INSERT INTO hub.session_figure (session_id, wg_id, task_id, started_at, requests, input_tokens, output_tokens,
        cache_read_tokens, cache_write_tokens, cost_micro_usd, charged_micro_usd, ended_ms, operations,
        failed_operations)
      SELECT NEW.id, NEW.wg_id, NEW.task_id, NEW.created_at, COALESCE(u.requests, 0), COALESCE(u.input_tokens, 0),
        COALESCE(u.output_tokens, 0), COALESCE(u.cache_read_tokens, 0), COALESCE(u.cache_write_tokens, 0),
        COALESCE(u.cost_micro_usd, 0), c.charged,
        COALESCE((extract(epoch FROM NEW.ended_at - NEW.created_at) * 1000)::bigint, 0), o.operations, o.failed
      FROM (SELECT COALESCE(sum(x.amount_micro_usd), 0) AS charged FROM hub.charge x WHERE x.session_id = NEW.id) c
      CROSS JOIN (SELECT count(*) AS operations,
          count(*) FILTER (WHERE x.state IN ('failed', 'denied', 'rejected', 'expired')) AS failed
        FROM hub.operation x WHERE x.session_id = NEW.id) o
      LEFT JOIN hub.usage_counter u ON u.session_id = NEW.id;
  END IF;
  RETURN NULL;
END
$$;
