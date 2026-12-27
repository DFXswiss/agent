-- 20261227073010_session_figure_locked: a step of the figures' fold never waits for a session row another writer holds
-- requires: 20261227042814_session_figure_waiting
--
-- `hub.session_figure_fold` holds its advisory lock and then writes the rows of the sessions. A transaction that moves
-- a session to another workgroup, task or start writes the session's row first and needs that advisory lock when it
-- deletes the session or gives it another ID afterwards (20261227042814_session_figure_waiting): the two waited for each
-- other, and PostgreSQL ended one of them (found by the review of #3168). No code of the hub moves a session today.
--
-- The step now locks the rows it will write first and leaves out those another transaction holds (`SKIP LOCKED`). Their
-- changes stay delta rows, which every read adds, until the next pass of the job. So a step that holds the advisory lock
-- waits for no row. It looks for its changes again without the sessions it left out until it holds the row of every
-- session among them, so the changes of a held session, however many, keep no other session waiting.
--
-- The lists of sessions are read as rows (`unnest`), so PostgreSQL looks each change up in a hash of them. Compared with
-- the array itself, a plan it reuses on a connection goes through the whole array for every waiting change: 330 ms per
-- step with 100,000 changes of 300 held sessions, now 41 ms at most (found by the review of #3204).
--
-- The function alone changes, no stored row does. The previous hub code runs on this schema unchanged.

CREATE OR REPLACE FUNCTION hub.session_figure_fold(p_rows integer) RETURNS integer
  LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
DECLARE
  folded integer;
  wanted uuid[];
  held uuid[];
  skipped uuid[] := '{}';
BEGIN
  IF NOT pg_try_advisory_xact_lock(hashtextextended('hub.session_figure_fold', 0)) THEN
    RETURN -1;
  END IF;
  LOOP
    SELECT array_agg(DISTINCT n.session_id) INTO wanted FROM (SELECT d.session_id FROM hub.session_figure_delta d
      WHERE d.session_id NOT IN (SELECT unnest(skipped))
        AND EXISTS (SELECT FROM hub.session_figure f WHERE f.session_id = d.session_id)
      ORDER BY d.id LIMIT p_rows) n;
    IF wanted IS NULL THEN
      RETURN 0;
    END IF;
    SELECT array_agg(h.session_id) INTO held FROM (SELECT f.session_id FROM hub.session_figure f
      WHERE f.session_id IN (SELECT unnest(wanted)) ORDER BY f.session_id FOR NO KEY UPDATE SKIP LOCKED) h;
    EXIT WHEN cardinality(held) = cardinality(wanted);
    skipped := skipped || ARRAY(SELECT unnest(wanted) EXCEPT SELECT unnest(held));
  END LOOP;
  WITH moved AS (DELETE FROM hub.session_figure_delta d
      WHERE d.id IN (SELECT n.id FROM hub.session_figure_delta n WHERE n.session_id IN (SELECT unnest(held))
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
