-- 20261226123000_session_figures: the usage, charges, runtime and operations of each session in one row, kept without a shared lock
-- requires: 0039_process_analysis
--
-- `GET /v1/device/workgroups/{{wg}}/usage` (`agent_hub.analysis.reads.usage`, V54 of
-- docs/platform/hub-call-inventory) sums the usage counters, charges, runtime and operations of the sessions a
-- workgroup started in a period of up to 92 days. It counted every operation and charge of all of these sessions, a
-- read that grows with the use of the platform (ADR-1191).
--
-- `hub.session_figure` holds one row per session with these sums, `ended_ms` its runtime once it ended (0 while it
-- runs), and the index `session_figure_wg` carries them, so a period is read from that index alone. A new session
-- gets its row from the trigger of `hub.session`. Every later change is a new row of `hub.session_figure_delta`,
-- inserted by the triggers of `hub.usage_counter`, `hub.charge`, `hub.operation` and `hub.session`: no writer updates
-- or locks a shared row, so two writers never wait for each other's sums (the pattern of
-- 20261222182519_session_active_order). The job `analysis.session_figures` calls `hub.session_figure_fold(rows)`
-- every 10 s: in one transaction it deletes at most `rows` delta rows and adds their sums to the rows of their
-- sessions, under an advisory lock, and it repeats that until no delta row waits. A reader's single statement sees
-- either the deltas or the sums that took them in.
--
-- Both tables are derived (`agent_hub.storage.history` class 3c), no export carries them: a restore inserts the
-- sessions, counters, charges and operations, and the triggers fill them again. The functions run with the owner's
-- rights, so the hub code reads the sums but cannot write them.
--
-- Back-fill: the sums of every stored session, in one read of each table. The hub is stopped while it migrates
-- (runbooks/platform-release.md steps 4 and 5), so no request waits for it. The previous hub code runs on this schema
-- unchanged: it does not read the new tables, and the triggers keep them for its writes.

CREATE TABLE hub.session_figure (
  session_id         uuid        PRIMARY KEY,
  wg_id              uuid        NOT NULL,
  task_id            uuid        NOT NULL,
  started_at         timestamptz NOT NULL,
  requests           bigint      NOT NULL DEFAULT 0,
  input_tokens       bigint      NOT NULL DEFAULT 0,
  output_tokens      bigint      NOT NULL DEFAULT 0,
  cache_read_tokens  bigint      NOT NULL DEFAULT 0,
  cache_write_tokens bigint      NOT NULL DEFAULT 0,
  cost_micro_usd     bigint      NOT NULL DEFAULT 0,
  charged_micro_usd  bigint      NOT NULL DEFAULT 0,
  ended_ms           bigint      NOT NULL DEFAULT 0,
  operations         bigint      NOT NULL DEFAULT 0,
  failed_operations  bigint      NOT NULL DEFAULT 0
);

CREATE TABLE hub.session_figure_delta (
  id                 bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  session_id         uuid   NOT NULL,
  requests           bigint NOT NULL DEFAULT 0,
  input_tokens       bigint NOT NULL DEFAULT 0,
  output_tokens      bigint NOT NULL DEFAULT 0,
  cache_read_tokens  bigint NOT NULL DEFAULT 0,
  cache_write_tokens bigint NOT NULL DEFAULT 0,
  cost_micro_usd     bigint NOT NULL DEFAULT 0,
  charged_micro_usd  bigint NOT NULL DEFAULT 0,
  ended_ms           bigint NOT NULL DEFAULT 0,
  operations         bigint NOT NULL DEFAULT 0,
  failed_operations  bigint NOT NULL DEFAULT 0
);
CREATE INDEX session_figure_delta_session ON hub.session_figure_delta (session_id);

INSERT INTO hub.session_figure (session_id, wg_id, task_id, started_at, requests, input_tokens, output_tokens,
    cache_read_tokens, cache_write_tokens, cost_micro_usd, charged_micro_usd, ended_ms, operations, failed_operations)
  SELECT s.id, s.wg_id, s.task_id, s.created_at, COALESCE(u.requests, 0), COALESCE(u.input_tokens, 0),
    COALESCE(u.output_tokens, 0), COALESCE(u.cache_read_tokens, 0), COALESCE(u.cache_write_tokens, 0),
    COALESCE(u.cost_micro_usd, 0), COALESCE(c.charged, 0),
    COALESCE((extract(epoch FROM s.ended_at - s.created_at) * 1000)::bigint, 0), COALESCE(o.operations, 0),
    COALESCE(o.failed, 0)
  FROM hub.session s
  LEFT JOIN hub.usage_counter u ON u.session_id = s.id
  LEFT JOIN (SELECT session_id, sum(amount_micro_usd) AS charged FROM hub.charge GROUP BY 1) c ON c.session_id = s.id
  LEFT JOIN (SELECT session_id, count(*) AS operations,
      count(*) FILTER (WHERE state IN ('failed', 'denied', 'rejected', 'expired')) AS failed
    FROM hub.operation GROUP BY 1) o ON o.session_id = s.id;

CREATE INDEX session_figure_wg ON hub.session_figure (wg_id, started_at) INCLUDE (task_id, session_id, requests,
  input_tokens, output_tokens, cache_read_tokens, cache_write_tokens, cost_micro_usd, charged_micro_usd, ended_ms,
  operations, failed_operations);
CREATE INDEX session_figure_task ON hub.session_figure (task_id);

-- A session gets its row with its insert. Its end, or a new start after one, changes its runtime; the workgroup, task
-- or start of a session does not change today, and a statement that changed one would find its row changed with it.
CREATE FUNCTION hub.session_figure_session() RETURNS trigger
  LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
BEGIN
  IF TG_OP = 'INSERT' THEN
    INSERT INTO hub.session_figure (session_id, wg_id, task_id, started_at, ended_ms)
      VALUES (NEW.id, NEW.wg_id, NEW.task_id, NEW.created_at,
        COALESCE((extract(epoch FROM NEW.ended_at - NEW.created_at) * 1000)::bigint, 0));
  ELSIF TG_OP = 'DELETE' THEN
    DELETE FROM hub.session_figure WHERE session_id = OLD.id;
  ELSE
    IF (NEW.wg_id, NEW.task_id, NEW.created_at) IS DISTINCT FROM (OLD.wg_id, OLD.task_id, OLD.created_at) THEN
      UPDATE hub.session_figure SET wg_id = NEW.wg_id, task_id = NEW.task_id, started_at = NEW.created_at
        WHERE session_id = NEW.id;
    END IF;
    INSERT INTO hub.session_figure_delta (session_id, ended_ms)
      SELECT NEW.id, d.ms FROM (SELECT
          COALESCE((extract(epoch FROM NEW.ended_at - NEW.created_at) * 1000)::bigint, 0)
          - COALESCE((extract(epoch FROM OLD.ended_at - OLD.created_at) * 1000)::bigint, 0) AS ms) d
      WHERE d.ms <> 0;
  END IF;
  RETURN NULL;
END
$$;
REVOKE ALL ON FUNCTION hub.session_figure_session() FROM PUBLIC;
CREATE TRIGGER session_figure_session AFTER INSERT OR DELETE ON hub.session
  FOR EACH ROW EXECUTE FUNCTION hub.session_figure_session();
CREATE TRIGGER session_figure_session_change AFTER UPDATE ON hub.session
  FOR EACH ROW WHEN (OLD.ended_at IS DISTINCT FROM NEW.ended_at OR OLD.created_at IS DISTINCT FROM NEW.created_at
    OR OLD.wg_id IS DISTINCT FROM NEW.wg_id OR OLD.task_id IS DISTINCT FROM NEW.task_id)
  EXECUTE FUNCTION hub.session_figure_session();
ALTER TABLE hub.session ENABLE ALWAYS TRIGGER session_figure_session;
ALTER TABLE hub.session ENABLE ALWAYS TRIGGER session_figure_session_change;

-- `session_id` is the key of `hub.usage_counter` and never changes: an update adds the differences of its counters.
CREATE FUNCTION hub.session_figure_usage() RETURNS trigger
  LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
BEGIN
  IF TG_OP = 'INSERT' THEN
    INSERT INTO hub.session_figure_delta (session_id, requests, input_tokens, output_tokens, cache_read_tokens,
        cache_write_tokens, cost_micro_usd)
      VALUES (NEW.session_id, NEW.requests, NEW.input_tokens, NEW.output_tokens,
        NEW.cache_read_tokens, NEW.cache_write_tokens, NEW.cost_micro_usd);
  ELSIF TG_OP = 'DELETE' THEN
    INSERT INTO hub.session_figure_delta (session_id, requests, input_tokens, output_tokens, cache_read_tokens,
        cache_write_tokens, cost_micro_usd)
      VALUES (OLD.session_id, -OLD.requests, -OLD.input_tokens, -OLD.output_tokens,
        -OLD.cache_read_tokens, -OLD.cache_write_tokens, -OLD.cost_micro_usd);
  ELSE
    INSERT INTO hub.session_figure_delta (session_id, requests, input_tokens, output_tokens, cache_read_tokens,
        cache_write_tokens, cost_micro_usd)
      VALUES (NEW.session_id, NEW.requests - OLD.requests, NEW.input_tokens - OLD.input_tokens,
        NEW.output_tokens - OLD.output_tokens, NEW.cache_read_tokens - OLD.cache_read_tokens,
        NEW.cache_write_tokens - OLD.cache_write_tokens, NEW.cost_micro_usd - OLD.cost_micro_usd);
  END IF;
  RETURN NULL;
END
$$;
REVOKE ALL ON FUNCTION hub.session_figure_usage() FROM PUBLIC;
CREATE TRIGGER usage_counter_figure AFTER INSERT OR DELETE ON hub.usage_counter
  FOR EACH ROW EXECUTE FUNCTION hub.session_figure_usage();
CREATE TRIGGER usage_counter_figure_change AFTER UPDATE ON hub.usage_counter
  FOR EACH ROW WHEN ((OLD.requests, OLD.input_tokens, OLD.output_tokens, OLD.cache_read_tokens, OLD.cache_write_tokens,
      OLD.cost_micro_usd) IS DISTINCT FROM (NEW.requests, NEW.input_tokens, NEW.output_tokens,
      NEW.cache_read_tokens, NEW.cache_write_tokens, NEW.cost_micro_usd))
  EXECUTE FUNCTION hub.session_figure_usage();
ALTER TABLE hub.usage_counter ENABLE ALWAYS TRIGGER usage_counter_figure;
ALTER TABLE hub.usage_counter ENABLE ALWAYS TRIGGER usage_counter_figure_change;

-- `hub.charge` is append-only: only an insert changes its sums.
CREATE FUNCTION hub.session_figure_charge() RETURNS trigger
  LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
BEGIN
  INSERT INTO hub.session_figure_delta (session_id, charged_micro_usd)
    SELECT n.session_id, sum(n.amount_micro_usd) FROM added n WHERE n.session_id IS NOT NULL
    GROUP BY 1 HAVING sum(n.amount_micro_usd) <> 0;
  RETURN NULL;
END
$$;
REVOKE ALL ON FUNCTION hub.session_figure_charge() FROM PUBLIC;
CREATE TRIGGER charge_figure AFTER INSERT ON hub.charge
  REFERENCING NEW TABLE AS added FOR EACH STATEMENT EXECUTE FUNCTION hub.session_figure_charge();
ALTER TABLE hub.charge ENABLE ALWAYS TRIGGER charge_figure;

-- An operation counts with its insert and as failed with the states of `agent_hub.analysis.reads.FAILED_STATES`; an
-- update between two states that count alike changes nothing and does not call the function.
CREATE FUNCTION hub.session_figure_operation() RETURNS trigger
  LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
BEGIN
  IF TG_OP = 'INSERT' THEN
    INSERT INTO hub.session_figure_delta (session_id, operations, failed_operations)
      SELECT n.session_id, count(*), count(*) FILTER (WHERE n.state IN ('failed', 'denied', 'rejected', 'expired'))
      FROM added n WHERE n.session_id IS NOT NULL GROUP BY 1;
  ELSIF TG_OP = 'DELETE' THEN
    INSERT INTO hub.session_figure_delta (session_id, operations, failed_operations)
      SELECT o.session_id, -count(*), -count(*) FILTER (WHERE o.state IN ('failed', 'denied', 'rejected', 'expired'))
      FROM removed o WHERE o.session_id IS NOT NULL GROUP BY 1;
  ELSE
    INSERT INTO hub.session_figure_delta (session_id, operations, failed_operations)
      SELECT x.session_id, sum(x.d),
        COALESCE(sum(x.d) FILTER (WHERE x.state IN ('failed', 'denied', 'rejected', 'expired')), 0)
      FROM (VALUES (OLD.session_id, OLD.state, -1), (NEW.session_id, NEW.state, 1)) AS x (session_id, state, d)
      WHERE x.session_id IS NOT NULL GROUP BY 1;
  END IF;
  RETURN NULL;
END
$$;
REVOKE ALL ON FUNCTION hub.session_figure_operation() FROM PUBLIC;
CREATE TRIGGER operation_figure AFTER INSERT ON hub.operation
  REFERENCING NEW TABLE AS added FOR EACH STATEMENT EXECUTE FUNCTION hub.session_figure_operation();
CREATE TRIGGER operation_figure_change AFTER UPDATE ON hub.operation
  FOR EACH ROW WHEN (OLD.session_id IS DISTINCT FROM NEW.session_id
    OR (OLD.state IN ('failed', 'denied', 'rejected', 'expired'))
      <> (NEW.state IN ('failed', 'denied', 'rejected', 'expired')))
  EXECUTE FUNCTION hub.session_figure_operation();
CREATE TRIGGER operation_figure_delete AFTER DELETE ON hub.operation
  REFERENCING OLD TABLE AS removed FOR EACH STATEMENT EXECUTE FUNCTION hub.session_figure_operation();
ALTER TABLE hub.operation ENABLE ALWAYS TRIGGER operation_figure;
ALTER TABLE hub.operation ENABLE ALWAYS TRIGGER operation_figure_change;
ALTER TABLE hub.operation ENABLE ALWAYS TRIGGER operation_figure_delete;

-- One step of the job `analysis.session_figures`: at most `p_rows` delta rows go into the rows of their sessions in
-- one transaction; the number of delta rows, or -1 when another fold holds the lock. The delta rows of a session that
-- is gone go with it.
CREATE FUNCTION hub.session_figure_fold(p_rows integer) RETURNS integer
  LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
DECLARE
  folded integer;
BEGIN
  IF NOT pg_try_advisory_xact_lock(hashtextextended('hub.session_figure_fold', 0)) THEN
    RETURN -1;
  END IF;
  WITH moved AS (DELETE FROM hub.session_figure_delta d
      WHERE d.id IN (SELECT n.id FROM hub.session_figure_delta n ORDER BY n.id LIMIT p_rows)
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
REVOKE ALL ON FUNCTION hub.session_figure_fold(integer) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION hub.session_figure_fold(integer) TO {writer};

REVOKE ALL ON hub.session_figure FROM PUBLIC;
GRANT SELECT ON hub.session_figure TO {writer};
REVOKE ALL ON hub.session_figure_delta FROM PUBLIC;
GRANT SELECT ON hub.session_figure_delta TO {writer};
