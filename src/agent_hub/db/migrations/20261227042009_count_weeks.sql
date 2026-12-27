-- 20261227042009_count_weeks: the kept counts of audit rows and operations also per hour and per seven days
-- requires: 20261226113000_audit_counts
-- requires: 20261226160742_operation_counts
--
-- `GET /v1/device/workgroups/{{wg}}/audit` and `.../operations` count a period of up to 92 days from `hub.audit_count`
-- and `hub.operation_count` (V54 of docs/platform/hub-call-inventory). The counts of each day hold one row per action
-- or type that occurs in it, so the 92 days of a workgroup with 400 actions were over 30,000 rows on several hundred
-- pages of the index, and 80 to 200 ms when none of them was in memory (reviews of #2841 and #2865, ADR-1191).
--
-- Both tables get the sum of seven days (`minutes` 10080, `hours` 168), counted from 1970-01-01 as all their parts
-- are, and `hub.audit_count` also that of an hour (`minutes` 60) between ten minutes and a day. The longest period
-- then reads at most 13 times seven days, 12 days, 46 hours and 10 times ten minutes. `hub.audit_prefix_count` has one
-- row per part and filter and stays as it is. The folds and `hub.prune_audit_reads` write the new parts with the
-- others, in the same transaction; otherwise the functions are unchanged. A fold of the audit takes 250 rows per step
-- instead of 500 (`agent_hub.audit.counts.FOLD_ROWS`), so a step writes no more than before.
--
-- Back-fill: the hours from the ten minutes and the seven days from the days already counted, so it reads neither
-- `hub.audit` nor `hub.operation`. The hub is stopped while it migrates (runbooks/platform-release.md steps 4 and 5).
-- The previous hub code runs on this schema unchanged: it names the parts it reads.

ALTER TABLE hub.audit_count DROP CONSTRAINT audit_count_minutes_check;
ALTER TABLE hub.audit_count ADD CONSTRAINT audit_count_minutes_check CHECK (minutes IN (10, 60, 1440, 10080));
ALTER TABLE hub.operation_count DROP CONSTRAINT operation_count_hours_check;
ALTER TABLE hub.operation_count ADD CONSTRAINT operation_count_hours_check CHECK (hours IN (1, 24, 168));

INSERT INTO hub.audit_count (wg_id, org_id, minutes, start, action, result, rows, first_seq, last_seq)
  SELECT c.wg_id, c.org_id, w.minutes,
    date_bin(make_interval(mins => w.minutes), c.start, timestamptz '1970-01-01 00:00:00+00'),
    c.action, c.result, sum(c.rows), min(c.first_seq), max(c.last_seq)
  FROM hub.audit_count c JOIN (VALUES (10, 60), (1440, 10080)) AS w (part, minutes) ON w.part = c.minutes
  GROUP BY 1, 2, 3, 4, 5, 6
  ORDER BY 1, 2, 3, 4, 5, 6;
INSERT INTO hub.operation_count (wg_id, hours, start, type, state, error_code, operations)
  SELECT c.wg_id, 168, date_bin(interval '168 hours', c.start, timestamptz '1970-01-01 00:00:00+00'),
    c.type, c.state, c.error_code, sum(c.operations)
  FROM hub.operation_count c WHERE c.hours = 24
  GROUP BY 1, 3, 4, 5, 6
  ORDER BY 1, 3, 4, 5, 6;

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
  INSERT INTO hub.audit_count AS c (wg_id, org_id, minutes, start, action, result, rows, first_seq, last_seq)
    SELECT a.wg_id, a.org_id, w.minutes,
      date_bin(make_interval(mins => w.minutes), a.at, timestamptz '1970-01-01 00:00:00+00'),
      a.action, a.result, count(*), min(a.seq), max(a.seq)
    FROM hub.audit a CROSS JOIN (VALUES (10), (60), (1440), (10080)) AS w (minutes)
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
  PERFORM set_config('hub.prune', 'audit.legacy_reads', true);
  WITH gone AS (DELETE FROM hub.audit a WHERE a.seq = ANY (p_seqs)
      RETURNING a.seq, a.at, a.wg_id, a.org_id, a.action, a.result),
    less AS (SELECT g.wg_id, g.org_id, w.minutes::smallint AS minutes,
        date_bin(make_interval(mins => w.minutes), g.at, timestamptz '1970-01-01 00:00:00+00') AS start,
        g.action, g.result, count(*) AS rows
      FROM gone g CROSS JOIN (VALUES (10), (60), (1440), (10080)) AS w (minutes)
      WHERE g.wg_id IS NOT NULL AND g.org_id IS NOT NULL
        AND g.seq <= (SELECT c.seq FROM hub.audit_count_cursor c WHERE c.id = 1)
      GROUP BY 1, 2, 3, 4, 5, 6),
    counted AS (UPDATE hub.audit_count c SET rows = c.rows - l.rows FROM less l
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
  DELETE FROM hub.audit_count c WHERE c.rows = 0;
  DELETE FROM hub.audit_prefix_count c WHERE c.rows = 0;
  RETURN removed;
END
$$;

CREATE OR REPLACE FUNCTION hub.operation_count_fold(p_rows integer) RETURNS integer
  LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
DECLARE
  folded integer;
BEGIN
  IF NOT pg_try_advisory_xact_lock(hashtextextended('hub.operation_count_fold', 0)) THEN
    RETURN -1;
  END IF;
  WITH moved AS (DELETE FROM hub.operation_count_delta d
      WHERE d.id IN (SELECT n.id FROM hub.operation_count_delta n ORDER BY n.id LIMIT p_rows)
      RETURNING d.wg_id, d.hour, d.type, d.state, d.error_code, d.operations),
    summed AS (SELECT m.wg_id, w.hours::smallint AS hours,
        date_bin(make_interval(hours => w.hours), m.hour, timestamptz '1970-01-01 00:00:00+00') AS start,
        m.type, m.state, m.error_code, sum(m.operations) AS operations
      FROM moved m CROSS JOIN (VALUES (1), (24), (168)) AS w (hours)
      GROUP BY 1, 2, 3, 4, 5, 6 HAVING sum(m.operations) <> 0),
    written AS (INSERT INTO hub.operation_count AS c (wg_id, hours, start, type, state, error_code, operations)
      SELECT wg_id, hours, start, type, state, error_code, operations FROM summed ORDER BY 1, 2, 3, 4, 5, 6
      ON CONFLICT (wg_id, hours, start, type, state, error_code)
        DO UPDATE SET operations = c.operations + EXCLUDED.operations RETURNING 1)
  SELECT count(*) INTO folded FROM moved;
  DELETE FROM hub.operation_count WHERE operations = 0;
  RETURN folded;
END
$$;
