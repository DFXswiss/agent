-- 20261227073011_audit_count_closed: the audit counts of the days and seven days that are over lie in a table written once
-- requires: 20261227042009_count_weeks
--
-- `GET /v1/device/workgroups/{{wg}}/audit?group_by=action` counts 92 days from the seven days and days of
-- `hub.audit_count` (V54 of docs/platform/hub-call-inventory). Each step of the job writes these rows again, in the
-- order the actions come, so their part of the index is two thirds empty: with 400 actions the first count of 92 days
-- after a restart read 596 pages in 62 to 117 ms (reviews of #3168, ADR-1191). The same rows written once in the order
-- of the index are a third of the pages.
--
-- * `hub.audit_count_open` is the table that was `hub.audit_count`: the folds write it as before.
-- * `hub.audit_count_closed` has its columns and its key and holds the days and seven days that are over. The job
--   `audit.counts` calls `hub.audit_count_close(false)` after its folds, once per part: it moves as a whole, sorted, in
--   one transaction, under the fold's lock. A part is over when the last counted audit row lies behind it.
-- * `hub.audit_count` is a view of both. The number of a part, action and result is the sum over its rows, which at most
--   one row of each table gives. So a row that comes later for such a day is counted in the open table and moves with the
--   next pass, and no number depends on when a part moves.
--
-- `hub.prune_audit_reads` takes the parts of the rows it removes back into the open table first; otherwise it and the
-- fold only name the table by its new name. The new table is derived like the other counts (`agent_hub.storage.history`
-- class 3c) and no export carries it: a restore counts and moves everything itself.
--
-- Back-fill: the parts that are over, from the counts alone (`hub.audit_count_close(true)`). The hub is stopped while it
-- migrates (runbooks/platform-release.md steps 4 and 5). The previous hub code serves its requests and runs its jobs on
-- this schema unchanged: it reads the view and calls the fold by their names; without the new step the days that are
-- over stay in the open table. Its export and restore refuse a table they do not know, as after every migration that
-- adds one: a backup runs with the code of its schema.

ALTER TABLE hub.audit_count RENAME TO audit_count_open;
CREATE INDEX audit_count_open_parts ON hub.audit_count_open (minutes, start) WHERE minutes > 10;

CREATE TABLE hub.audit_count_closed (
  wg_id     uuid        NOT NULL,
  org_id    uuid        NOT NULL,
  minutes   smallint    NOT NULL CHECK (minutes IN (1440, 10080)),
  start     timestamptz NOT NULL CHECK (extract(epoch FROM start) % (minutes * 60) = 0),
  action    text        COLLATE "C" NOT NULL,
  result    text        NOT NULL,
  rows      bigint      NOT NULL CHECK (rows >= 0),
  first_seq bigint      NOT NULL,
  last_seq  bigint      NOT NULL CHECK (last_seq >= first_seq),
  PRIMARY KEY (wg_id, org_id, minutes, start, action, result) INCLUDE (rows, first_seq, last_seq)
) WITH (
  autovacuum_vacuum_scale_factor = 0,
  autovacuum_vacuum_threshold = 10000,
  autovacuum_vacuum_insert_scale_factor = 0,
  autovacuum_vacuum_insert_threshold = 1000
);

CREATE VIEW hub.audit_count AS
  SELECT o.wg_id, o.org_id, o.minutes, o.start, o.action, o.result, o.rows, o.first_seq, o.last_seq
    FROM hub.audit_count_open o
  UNION ALL
  SELECT c.wg_id, c.org_id, c.minutes, c.start, c.action, c.result, c.rows, c.first_seq, c.last_seq
    FROM hub.audit_count_closed c;

-- The days and seven days of a workgroup that are over move into `hub.audit_count_closed`: the oldest one, which is a step
-- of the job `audit.counts` after its folds, or (`p_all`) every one in one statement, for this migration and a restore,
-- where no request waits. The number of parts moved, or -1 when a fold holds the lock.
CREATE FUNCTION hub.audit_count_close(p_all boolean) RETURNS integer
  LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
DECLARE
  reached timestamptz;
  part record;
  moved integer;
BEGIN
  IF NOT pg_try_advisory_xact_lock(hashtextextended('hub.audit_count_fold', 0)) THEN
    RETURN -1;
  END IF;
  SELECT a.at INTO reached FROM hub.audit a
    WHERE a.seq <= (SELECT c.seq FROM hub.audit_count_cursor c WHERE c.id = 1) ORDER BY a.seq DESC LIMIT 1;
  IF p_all THEN
    WITH gone AS (DELETE FROM hub.audit_count_open o
        WHERE o.minutes > 10 AND o.start + make_interval(mins => o.minutes) <= reached
        RETURNING o.wg_id, o.org_id, o.minutes, o.start, o.action, o.result, o.rows, o.first_seq, o.last_seq),
      put AS (INSERT INTO hub.audit_count_closed AS c
        (wg_id, org_id, minutes, start, action, result, rows, first_seq, last_seq)
        SELECT g.wg_id, g.org_id, g.minutes, g.start, g.action, g.result, g.rows, g.first_seq, g.last_seq
        FROM gone g ORDER BY 1, 2, 3, 4, 5, 6
        ON CONFLICT (wg_id, org_id, minutes, start, action, result) DO UPDATE SET rows = c.rows + EXCLUDED.rows,
        first_seq = least(c.first_seq, EXCLUDED.first_seq), last_seq = greatest(c.last_seq, EXCLUDED.last_seq))
    SELECT count(*) INTO moved FROM (SELECT DISTINCT g.wg_id, g.org_id, g.minutes, g.start FROM gone g) p;
    RETURN moved;
  END IF;
  SELECT n.wg_id, n.org_id, n.minutes, n.start INTO part FROM (
    (SELECT o.wg_id, o.org_id, o.minutes, o.start FROM hub.audit_count_open o
      WHERE o.minutes = 1440 AND o.start <= reached - interval '1 day' ORDER BY o.start LIMIT 1)
    UNION ALL
    (SELECT o.wg_id, o.org_id, o.minutes, o.start FROM hub.audit_count_open o
      WHERE o.minutes = 10080 AND o.start <= reached - interval '7 days' ORDER BY o.start LIMIT 1)) n
    ORDER BY n.start LIMIT 1;
  IF NOT FOUND THEN
    RETURN 0;
  END IF;
  WITH gone AS (DELETE FROM hub.audit_count_open o WHERE o.wg_id = part.wg_id AND o.org_id = part.org_id
      AND o.minutes = part.minutes AND o.start = part.start
      RETURNING o.wg_id, o.org_id, o.minutes, o.start, o.action, o.result, o.rows, o.first_seq, o.last_seq)
    INSERT INTO hub.audit_count_closed AS c (wg_id, org_id, minutes, start, action, result, rows, first_seq, last_seq)
    SELECT g.wg_id, g.org_id, g.minutes, g.start, g.action, g.result, g.rows, g.first_seq, g.last_seq
    FROM gone g ORDER BY 5, 6
    ON CONFLICT (wg_id, org_id, minutes, start, action, result) DO UPDATE SET rows = c.rows + EXCLUDED.rows,
      first_seq = least(c.first_seq, EXCLUDED.first_seq), last_seq = greatest(c.last_seq, EXCLUDED.last_seq);
  RETURN 1;
END
$$;
REVOKE ALL ON FUNCTION hub.audit_count_close(boolean) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION hub.audit_count_close(boolean) TO {writer};

SELECT hub.audit_count_close(true);

CREATE OR REPLACE FUNCTION hub.audit_count_fold(p_rows integer) RETURNS integer
  LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
DECLARE
  folded bigint;
  reached bigint;
  taken integer;
BEGIN
  IF NOT pg_try_advisory_xact_lock(hashtextextended('hub.audit_count_fold', 0)) THEN
    RETURN -1;
  END IF;
  SELECT c.seq INTO STRICT folded FROM hub.audit_count_cursor c WHERE c.id = 1;
  SELECT max(n.seq), count(*) INTO reached, taken
    FROM (SELECT a.seq FROM hub.audit a WHERE a.seq > folded ORDER BY a.seq LIMIT p_rows) n;
  IF taken = 0 THEN
    RETURN 0;
  END IF;
  INSERT INTO hub.audit_count_open AS c (wg_id, org_id, minutes, start, action, result, rows, first_seq, last_seq)
    SELECT a.wg_id, a.org_id, w.minutes,
      date_bin(make_interval(mins => w.minutes), a.at, timestamptz '1970-01-01 00:00:00+00'),
      a.action, a.result, count(*), min(a.seq), max(a.seq)
    FROM hub.audit a CROSS JOIN (VALUES (10), (1440), (10080)) AS w (minutes)
    WHERE a.seq > folded AND a.seq <= reached AND a.wg_id IS NOT NULL AND a.org_id IS NOT NULL
      AND NOT (a.action = 'task.rank' AND COALESCE(a.detail ->> 'cause', '') = 'spread')
    GROUP BY 1, 2, 3, 4, 5, 6
    ON CONFLICT (wg_id, org_id, minutes, start, action, result) DO UPDATE SET rows = c.rows + EXCLUDED.rows,
      first_seq = least(c.first_seq, EXCLUDED.first_seq), last_seq = greatest(c.last_seq, EXCLUDED.last_seq);
  INSERT INTO hub.audit_prefix_count AS c (wg_id, org_id, prefix, minutes, start, rows, first_seq, last_seq)
    SELECT a.wg_id, a.org_id, k.prefix, a.minutes, a.start, sum(a.rows), min(a.first_seq), max(a.last_seq)
    FROM (SELECT r.wg_id, r.org_id, w.minutes,
        date_bin(make_interval(mins => w.minutes), r.at, timestamptz '1970-01-01 00:00:00+00') AS start,
        r.action, count(*) AS rows, min(r.seq) AS first_seq, max(r.seq) AS last_seq
      FROM hub.audit r CROSS JOIN (VALUES (10), (1440)) AS w (minutes)
      WHERE r.seq > folded AND r.seq <= reached AND r.wg_id IS NOT NULL AND r.org_id IS NOT NULL
        AND NOT (r.action = 'task.rank' AND COALESCE(r.detail ->> 'cause', '') = 'spread')
      GROUP BY 1, 2, 3, 4, 5) a
    CROSS JOIN LATERAL (SELECT '' AS prefix UNION ALL
      SELECT array_to_string((string_to_array(a.action, '.'))[1:n], '.') || '.'
      FROM generate_series(1, cardinality(string_to_array(a.action, '.'))) n) AS k
    GROUP BY 1, 2, 3, 4, 5
    ON CONFLICT (wg_id, org_id, prefix, minutes, start) DO UPDATE SET rows = c.rows + EXCLUDED.rows,
      first_seq = least(c.first_seq, EXCLUDED.first_seq), last_seq = greatest(c.last_seq, EXCLUDED.last_seq);
  UPDATE hub.audit_count_cursor SET seq = reached WHERE id = 1;
  RETURN taken;
END
$$;

CREATE OR REPLACE FUNCTION hub.prune_audit_reads(p_seqs bigint[]) RETURNS bigint
  LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
DECLARE
  removed bigint;
BEGIN
  IF EXISTS (SELECT 1 FROM hub.audit_anchor) THEN
    RAISE EXCEPTION 'the audit has its anchor: no row leaves it any more' USING ERRCODE = 'P0001';
  END IF;
  PERFORM pg_advisory_xact_lock(hashtextextended('hub.audit_count_fold', 0));
  WITH part AS (SELECT DISTINCT a.wg_id, a.org_id, w.minutes,
        date_bin(make_interval(mins => w.minutes), a.at, timestamptz '1970-01-01 00:00:00+00') AS start
      FROM hub.audit a CROSS JOIN (VALUES (1440), (10080)) AS w (minutes) WHERE a.seq = ANY (p_seqs)),
    back AS (DELETE FROM hub.audit_count_closed k USING part p
      WHERE k.wg_id = p.wg_id AND k.org_id = p.org_id AND k.minutes = p.minutes AND k.start = p.start
      RETURNING k.wg_id, k.org_id, k.minutes, k.start, k.action, k.result, k.rows, k.first_seq, k.last_seq)
    INSERT INTO hub.audit_count_open AS c (wg_id, org_id, minutes, start, action, result, rows, first_seq, last_seq)
    SELECT b.wg_id, b.org_id, b.minutes, b.start, b.action, b.result, b.rows, b.first_seq, b.last_seq FROM back b
    ON CONFLICT (wg_id, org_id, minutes, start, action, result) DO UPDATE SET rows = c.rows + EXCLUDED.rows,
      first_seq = least(c.first_seq, EXCLUDED.first_seq), last_seq = greatest(c.last_seq, EXCLUDED.last_seq);
  PERFORM set_config('hub.prune', 'audit.legacy_reads', true);
  WITH gone AS (DELETE FROM hub.audit a WHERE a.seq = ANY (p_seqs)
      RETURNING a.seq, a.at, a.wg_id, a.org_id, a.action, a.result),
    less AS (SELECT g.wg_id, g.org_id, w.minutes::smallint AS minutes,
        date_bin(make_interval(mins => w.minutes), g.at, timestamptz '1970-01-01 00:00:00+00') AS start,
        g.action, g.result, count(*) AS rows
      FROM gone g CROSS JOIN (VALUES (10), (1440), (10080)) AS w (minutes)
      WHERE g.wg_id IS NOT NULL AND g.org_id IS NOT NULL
        AND g.seq <= (SELECT c.seq FROM hub.audit_count_cursor c WHERE c.id = 1)
      GROUP BY 1, 2, 3, 4, 5, 6),
    counted AS (UPDATE hub.audit_count_open c SET rows = c.rows - l.rows FROM less l
      WHERE c.wg_id = l.wg_id AND c.org_id = l.org_id AND c.minutes = l.minutes AND c.start = l.start
        AND c.action = l.action AND c.result = l.result),
    prefixed AS (UPDATE hub.audit_prefix_count c SET rows = c.rows - p.rows
      FROM (SELECT l.wg_id, l.org_id, k.prefix, l.minutes, l.start, sum(l.rows) AS rows
        FROM less l CROSS JOIN LATERAL (SELECT '' AS prefix UNION ALL
      SELECT array_to_string((string_to_array(l.action, '.'))[1:n], '.') || '.'
      FROM generate_series(1, cardinality(string_to_array(l.action, '.'))) n) AS k
        GROUP BY 1, 2, 3, 4, 5) p
      WHERE c.wg_id = p.wg_id AND c.org_id = p.org_id AND c.prefix = p.prefix AND c.minutes = p.minutes
        AND c.start = p.start)
  SELECT count(*) INTO removed FROM gone;
  PERFORM set_config('hub.prune', '', true);
  DELETE FROM hub.audit_count_open c WHERE c.rows = 0;
  DELETE FROM hub.audit_prefix_count c WHERE c.rows = 0;
  RETURN removed;
END
$$;

REVOKE ALL ON hub.audit_count_closed FROM PUBLIC;
GRANT SELECT ON hub.audit_count_closed TO {writer};
REVOKE ALL ON hub.audit_count FROM PUBLIC;
GRANT SELECT ON hub.audit_count TO {writer};
