-- 20261226113000_audit_counts: the number of audit rows per workgroup, organization, ten minutes and UTC day, action and result, with the seq range they lie in
-- requires: 0039_process_analysis
-- requires: 20261215135608_audit_anchor
--
-- `GET /v1/device/workgroups/{{wg}}/audit` (`agent_hub.analysis.reads.audit`, V54 of docs/platform/hub-call-inventory)
-- lists and counts the audit rows of a workgroup in a period of up to 92 days. The counts read every row of the period,
-- and a page of a rare action or of a period far back walked every newer row: reads that grow with the use of the
-- platform (ADR-1191).
--
-- `hub.audit_count` holds the number of rows of a workgroup with an action and a result in ten minutes (`minutes` 10)
-- and in a UTC day (`minutes` 1440), with the smallest and largest `seq` among them, so a page knows which actions
-- occur in its period and where. The job `audit.counts` calls `hub.audit_count_fold(rows)` every 10 s: it takes the
-- rows after `hub.audit_count_cursor` in the order of `seq`. The chain is written in that order under the audit lock,
-- so a row that is visible has every row before it visible too, and no trigger is needed: the insert of an audit row
-- stays as it is. A reader takes the rows after the cursor from the audit itself. The rows no list shows (the spread
-- row of a move, `agent_hub.audit.query.HIDDEN`) and the rows without a workgroup or an organization are not counted.
-- The organization is part of the key, because an audit row may name a workgroup of another organization
-- (`agent_hub.audit.placement`): no list of the workgroup shows such a row, so its counts must not either.
--
-- `hub.audit_prefix_count` holds the same numbers for each filter a page can have instead of each action: the prefix
-- '' counts every row and `read.` those of the action `read` and of its dotted group. A page finds where its rows
-- lie from the few rows of its one prefix, however many actions the workgroup has: with 402 actions, the counts of a
-- period of 92 days per action were 2,144 pages, and a page that read them all took 66 to 189 ms from the disk.
--
-- Audit rows leave only through `hub.prune_audit_reads` (ADR-063 section 6): it takes them out of the counts too. The
-- seq ranges stay, an outer bound of the rows that remain. The tables are derived (`agent_hub.storage.history` class
-- 3c), no export carries them: a restored hub starts at the cursor 0 and the job counts its audit again. The
-- functions run with the owner's rights, so the hub code reads the counts but cannot write them.
--
-- The primary key carries the number and the seq range, so a period is read from it alone: the 9,483 counts of a page's
-- period lay on 4,312 table pages and took 300 ms when none of them was in memory. PostgreSQL reads a row from an index
-- alone only where a vacuum has marked its table page, so `hub.audit_count` is vacuumed every 10,000 rows, and
-- `hub.audit` too, for the indexes of 20261226174500_audit_scope_indexes.
--
-- Back-fill: the counts of every stored row, in one read of `hub.audit`. The hub is stopped while it migrates
-- (runbooks/platform-release.md steps 4 and 5), so no request waits for it. The previous hub code runs on this schema
-- unchanged: it does not read the new tables, and the fold catches up with the rows it writes.

CREATE TABLE hub.audit_count (
  wg_id     uuid        NOT NULL,
  org_id    uuid        NOT NULL,
  minutes   smallint    NOT NULL CHECK (minutes IN (10, 1440)),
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
  autovacuum_vacuum_insert_threshold = 10000
);

CREATE TABLE hub.audit_prefix_count (
  wg_id     uuid        NOT NULL,
  org_id    uuid        NOT NULL,
  prefix    text        COLLATE "C" NOT NULL CHECK (prefix = '' OR right(prefix, 1) = '.'),
  minutes   smallint    NOT NULL CHECK (minutes IN (10, 1440)),
  start     timestamptz NOT NULL CHECK (extract(epoch FROM start) % (minutes * 60) = 0),
  rows      bigint      NOT NULL CHECK (rows >= 0),
  first_seq bigint      NOT NULL,
  last_seq  bigint      NOT NULL CHECK (last_seq >= first_seq),
  PRIMARY KEY (wg_id, org_id, prefix, minutes, start) INCLUDE (rows, first_seq, last_seq)
) WITH (
  autovacuum_vacuum_scale_factor = 0,
  autovacuum_vacuum_threshold = 10000,
  autovacuum_vacuum_insert_scale_factor = 0,
  autovacuum_vacuum_insert_threshold = 10000
);

CREATE TABLE hub.audit_count_cursor (
  id  smallint PRIMARY KEY CHECK (id = 1),
  seq bigint   NOT NULL CHECK (seq >= 0)
);

INSERT INTO hub.audit_count_cursor (id, seq) SELECT 1, COALESCE(max(seq), 0) FROM hub.audit;
INSERT INTO hub.audit_count (wg_id, org_id, minutes, start, action, result, rows, first_seq, last_seq)
  SELECT a.wg_id, a.org_id, w.minutes, date_bin(make_interval(mins => w.minutes), a.start, timestamptz '2000-01-01 00:00:00+00'),
    a.action, a.result, sum(a.rows), min(a.first_seq), max(a.last_seq)
  FROM (SELECT wg_id, org_id, date_bin(interval '10 minutes', at, timestamptz '2000-01-01 00:00:00+00') AS start,
      action, result, count(*) AS rows, min(seq) AS first_seq, max(seq) AS last_seq
    FROM hub.audit
    WHERE wg_id IS NOT NULL AND org_id IS NOT NULL AND NOT (action = 'task.rank' AND COALESCE(detail ->> 'cause', '') = 'spread')
    GROUP BY 1, 2, 3, 4, 5) a
  CROSS JOIN (VALUES (10), (1440)) AS w (minutes)
  GROUP BY 1, 2, 3, 4, 5, 6
  ORDER BY 1, 2, 3, 4, 5, 6;
INSERT INTO hub.audit_prefix_count (wg_id, org_id, prefix, minutes, start, rows, first_seq, last_seq)
  SELECT c.wg_id, c.org_id, k.prefix, c.minutes, c.start, sum(c.rows), min(c.first_seq), max(c.last_seq)
  FROM hub.audit_count c CROSS JOIN LATERAL (SELECT '' AS prefix UNION ALL
      SELECT array_to_string((string_to_array(c.action, '.'))[1:n], '.') || '.'
      FROM generate_series(1, cardinality(string_to_array(c.action, '.'))) n) AS k
  GROUP BY 1, 2, 3, 4, 5
  ORDER BY 1, 2, 3, 4, 5;

-- One step of the job `audit.counts`: the next rows of the chain, at most `p_rows`, go into their ten minutes and their
-- day and the cursor moves to the last of them, in one transaction. The number of rows taken, or -1 when another fold
-- holds the lock.
CREATE FUNCTION hub.audit_count_fold(p_rows integer) RETURNS integer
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
      date_bin(make_interval(mins => w.minutes), a.at, timestamptz '2000-01-01 00:00:00+00'),
      a.action, a.result, count(*), min(a.seq), max(a.seq)
    FROM hub.audit a CROSS JOIN (VALUES (10), (1440)) AS w (minutes)
    WHERE a.seq > folded AND a.seq <= reached AND a.wg_id IS NOT NULL AND a.org_id IS NOT NULL
      AND NOT (a.action = 'task.rank' AND COALESCE(a.detail ->> 'cause', '') = 'spread')
    GROUP BY 1, 2, 3, 4, 5, 6
    ON CONFLICT (wg_id, org_id, minutes, start, action, result) DO UPDATE SET rows = c.rows + EXCLUDED.rows,
      first_seq = least(c.first_seq, EXCLUDED.first_seq), last_seq = greatest(c.last_seq, EXCLUDED.last_seq);
  INSERT INTO hub.audit_prefix_count AS c (wg_id, org_id, prefix, minutes, start, rows, first_seq, last_seq)
    SELECT a.wg_id, a.org_id, k.prefix, a.minutes, a.start, sum(a.rows), min(a.first_seq), max(a.last_seq)
    FROM (SELECT r.wg_id, r.org_id, w.minutes,
        date_bin(make_interval(mins => w.minutes), r.at, timestamptz '2000-01-01 00:00:00+00') AS start,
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
REVOKE ALL ON FUNCTION hub.audit_count_fold(integer) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION hub.audit_count_fold(integer) TO {writer};

-- The one removal of audit rows (20261215135608_audit_anchor, unchanged in what it removes and when it refuses) also
-- takes the rows it removes out of the counts; the fold's lock keeps the cursor still meanwhile.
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
        date_bin(make_interval(mins => w.minutes), g.at, timestamptz '2000-01-01 00:00:00+00') AS start,
        g.action, g.result, count(*) AS rows
      FROM gone g CROSS JOIN (VALUES (10), (1440)) AS w (minutes)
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

ALTER TABLE hub.audit SET (autovacuum_vacuum_insert_scale_factor = 0, autovacuum_vacuum_insert_threshold = 10000);

REVOKE ALL ON hub.audit_count FROM PUBLIC;
GRANT SELECT ON hub.audit_count TO {writer};
REVOKE ALL ON hub.audit_prefix_count FROM PUBLIC;
GRANT SELECT ON hub.audit_prefix_count TO {writer};
REVOKE ALL ON hub.audit_count_cursor FROM PUBLIC;
GRANT SELECT ON hub.audit_count_cursor TO {writer};
