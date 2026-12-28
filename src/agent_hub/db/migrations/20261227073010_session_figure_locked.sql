-- 20261227073010_session_figure_locked: a step of the figures' fold never waits for a session row another writer holds
-- requires: 20261227042814_session_figure_waiting
--
-- `hub.session_figure_fold` holds its advisory lock and then writes the rows of the sessions. A transaction that moves
-- a session to another workgroup, task or start writes the session's row first and needs that advisory lock when it
-- deletes the session or gives it another ID afterwards (20261227042814_session_figure_waiting): the two waited for each
-- other, and PostgreSQL ended one of them (found by the review of #3168). No code of the hub moves a session today.
--
-- The step now goes through the waiting changes in their order, locks the row of each one's session and leaves out the
-- changes of a session another transaction holds (`SKIP LOCKED`), until it has `p_rows`. The changes it leaves out stay
-- delta rows, which every read adds, until a later pass of the job. So a step that holds the advisory lock waits for no
-- row, and the changes of a held session keep no other session waiting.
--
-- A step looks at no more than 20 times `p_rows` changes, so its time has a bound however many changes wait and whoever
-- holds their sessions (reviews of #3204). When all of these are of held sessions, the others wait for the end of the
-- transaction that holds them.
--
-- The function alone changes, no stored row does. The previous hub code runs on this schema unchanged.

CREATE OR REPLACE FUNCTION hub.session_figure_fold(p_rows integer) RETURNS integer
  LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
DECLARE
  folded integer;
  taken bigint[];
BEGIN
  IF NOT pg_try_advisory_xact_lock(hashtextextended('hub.session_figure_fold', 0)) THEN
    RETURN -1;
  END IF;
  SELECT array_agg(n.id) INTO taken FROM (SELECT w.id FROM (SELECT d.id, d.session_id FROM hub.session_figure_delta d
        WHERE EXISTS (SELECT FROM hub.session_figure g WHERE g.session_id = d.session_id)
        ORDER BY d.id LIMIT p_rows::bigint * 20) w
      JOIN hub.session_figure f ON f.session_id = w.session_id
      ORDER BY w.id LIMIT p_rows FOR NO KEY UPDATE OF f SKIP LOCKED) n;
  WITH moved AS (DELETE FROM hub.session_figure_delta d WHERE d.id IN (SELECT unnest(taken))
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
