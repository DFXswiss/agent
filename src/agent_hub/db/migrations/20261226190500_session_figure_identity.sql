-- 20261226190500_session_figure_identity: the kept figures follow a changed session ID and a returning session
-- requires: 20261226123000_session_figures
--
-- `hub.session_figure` (20261226123000_session_figures) kept the figures of the old session when a usage counter moved
-- to another one, lost them when the ID of a session changed, and started a session that was deleted and inserted again
-- at zero although its counters, charges and operations were still stored: the job folds the changes of a session that
-- is not there into nothing. No code of the hub makes one of these writes today; the figures equal their tables for
-- them all the same.
--
-- * A usage counter that moves takes its figures from the old session to the new one, as an operation that moves does
--   already.
-- * A session takes its figures from its usage counter, charges and operations when it is inserted or takes a new ID:
--   three reads by index (`usage_counter`'s key, `charge_session`, `operation_session`), empty for a new session. The
--   same statement deletes the changes of this session that wait for the job, so both see the same rows and nothing is
--   counted twice. One statement that inserts a session together with its counter, charges or operations would count
--   them twice; the hub has none.
--
-- The functions and triggers alone change, no stored row does. The previous hub code runs on this schema unchanged.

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
CREATE OR REPLACE TRIGGER session_figure_session_change AFTER UPDATE ON hub.session
  FOR EACH ROW WHEN (OLD.id IS DISTINCT FROM NEW.id OR OLD.ended_at IS DISTINCT FROM NEW.ended_at
    OR OLD.created_at IS DISTINCT FROM NEW.created_at OR OLD.wg_id IS DISTINCT FROM NEW.wg_id
    OR OLD.task_id IS DISTINCT FROM NEW.task_id)
  EXECUTE FUNCTION hub.session_figure_session();
ALTER TABLE hub.session ENABLE ALWAYS TRIGGER session_figure_session_change;

CREATE OR REPLACE FUNCTION hub.session_figure_usage() RETURNS trigger
  LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
BEGIN
  IF TG_OP <> 'INSERT' AND (TG_OP = 'DELETE' OR OLD.session_id <> NEW.session_id) THEN
    INSERT INTO hub.session_figure_delta (session_id, requests, input_tokens, output_tokens, cache_read_tokens,
        cache_write_tokens, cost_micro_usd)
      VALUES (OLD.session_id, -OLD.requests, -OLD.input_tokens, -OLD.output_tokens,
        -OLD.cache_read_tokens, -OLD.cache_write_tokens, -OLD.cost_micro_usd);
  END IF;
  IF TG_OP = 'INSERT' OR (TG_OP = 'UPDATE' AND OLD.session_id <> NEW.session_id) THEN
    INSERT INTO hub.session_figure_delta (session_id, requests, input_tokens, output_tokens, cache_read_tokens,
        cache_write_tokens, cost_micro_usd)
      VALUES (NEW.session_id, NEW.requests, NEW.input_tokens, NEW.output_tokens,
        NEW.cache_read_tokens, NEW.cache_write_tokens, NEW.cost_micro_usd);
  ELSIF TG_OP = 'UPDATE' THEN
    INSERT INTO hub.session_figure_delta (session_id, requests, input_tokens, output_tokens, cache_read_tokens,
        cache_write_tokens, cost_micro_usd)
      VALUES (NEW.session_id, NEW.requests - OLD.requests, NEW.input_tokens - OLD.input_tokens,
        NEW.output_tokens - OLD.output_tokens, NEW.cache_read_tokens - OLD.cache_read_tokens,
        NEW.cache_write_tokens - OLD.cache_write_tokens, NEW.cost_micro_usd - OLD.cost_micro_usd);
  END IF;
  RETURN NULL;
END
$$;
CREATE OR REPLACE TRIGGER usage_counter_figure_change AFTER UPDATE ON hub.usage_counter
  FOR EACH ROW WHEN ((OLD.session_id, OLD.requests, OLD.input_tokens, OLD.output_tokens, OLD.cache_read_tokens,
      OLD.cache_write_tokens, OLD.cost_micro_usd) IS DISTINCT FROM (NEW.session_id, NEW.requests, NEW.input_tokens,
      NEW.output_tokens, NEW.cache_read_tokens, NEW.cache_write_tokens, NEW.cost_micro_usd))
  EXECUTE FUNCTION hub.session_figure_usage();
ALTER TABLE hub.usage_counter ENABLE ALWAYS TRIGGER usage_counter_figure_change;
