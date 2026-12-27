-- 20261226160742_operation_counts: the number of operations per workgroup, UTC hour and day, type, state and error code, kept without a shared row
-- requires: 0039_process_analysis
--
-- `GET /v1/device/workgroups/{{wg}}/operations?group_by=type` (`agent_hub.analysis.reads.operations`, V54 of
-- docs/platform/hub-call-inventory) counts the operations of a workgroup per type, state and error code in a period of
-- up to 92 days. It read every operation of the period, a read that grows with the use of the platform (ADR-1191).
--
-- The number of operations of a workgroup created in a UTC hour with a type, state and error code (`''`: none) is the
-- row of `hub.operation_count` (`hours` 1, the folded number) plus the rows of `hub.operation_count_delta` of that hour
-- (the changes not folded yet). `hub.operation_count` also holds the sum of each UTC day (`hours` 24), so a long period
-- reads days and only its edges read hours. The statement triggers `operation_count_delta`,
-- `operation_count_delta_change` and `operation_count_delta_delete` of every insert, update and delete of operations
-- only INSERT new delta rows, one per number a statement changes: no writer updates or locks a shared row, so two
-- writers never wait for each other's counts (the pattern of 20261222182519_session_active_order). The job
-- `analysis.operation_counts` calls `hub.operation_count_fold(rows)` every 10 s: in one transaction it deletes at most
-- `rows` delta rows it sees, adds their sums to the hour and the day and removes the rows that reach 0; only the fold
-- writes `hub.operation_count`, under an advisory lock, and the job repeats it until no delta row waits. A reader's
-- single statement sees either the deltas or the numbers that took them in. Both tables are derived
-- (`agent_hub.storage.history` class 3c), no export carries them: a restore inserts the operations, and the trigger
-- counts them again. The functions run with the owner's rights, so the hub code reads the numbers but cannot write
-- them.
--
-- The primary key carries the number, so a period is read from it alone and not row by row from table pages all over
-- `hub.operation_count`. PostgreSQL does so only where a vacuum has marked the table page, so one runs every 10,000
-- changed or inserted rows.
--
-- Back-fill: the numbers of every stored operation, in one read of `hub.operation`. The hub is stopped while it
-- migrates (runbooks/platform-release.md steps 4 and 5), so no request waits for it. The previous hub code runs on this
-- schema unchanged: it does not read the new tables, and the triggers keep them for its writes.

CREATE TABLE hub.operation_count (
  wg_id      uuid        NOT NULL,
  hours      smallint    NOT NULL CHECK (hours IN (1, 24)),
  start      timestamptz NOT NULL CHECK (extract(epoch FROM start) % (hours * 3600) = 0),
  type       text        NOT NULL,
  state      text        NOT NULL,
  error_code text        NOT NULL,
  operations bigint      NOT NULL,
  PRIMARY KEY (wg_id, hours, start, type, state, error_code) INCLUDE (operations)
) WITH (
  autovacuum_vacuum_scale_factor = 0,
  autovacuum_vacuum_threshold = 10000,
  autovacuum_vacuum_insert_scale_factor = 0,
  autovacuum_vacuum_insert_threshold = 10000
);
CREATE INDEX operation_count_empty ON hub.operation_count (wg_id) WHERE operations = 0;

CREATE TABLE hub.operation_count_delta (
  id         bigint      GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  wg_id      uuid        NOT NULL,
  hour       timestamptz NOT NULL CHECK (extract(epoch FROM hour) % 3600 = 0),
  type       text        NOT NULL,
  state      text        NOT NULL,
  error_code text        NOT NULL,
  operations bigint      NOT NULL
);
CREATE INDEX operation_count_delta_wg ON hub.operation_count_delta (wg_id, hour);

INSERT INTO hub.operation_count (wg_id, hours, start, type, state, error_code, operations)
  SELECT o.wg_id, w.hours, date_bin(make_interval(hours => w.hours), o.hour, timestamptz '2000-01-01 00:00:00+00'),
    o.type, o.state, o.error_code, sum(o.operations)
  FROM (SELECT wg_id, date_bin(interval '1 hour', created_at, timestamptz '2000-01-01 00:00:00+00') AS hour, type,
      state, COALESCE(error_code, '') AS error_code, count(*) AS operations
    FROM hub.operation GROUP BY 1, 2, 3, 4, 5) o
  CROSS JOIN (VALUES (1), (24)) AS w (hours)
  GROUP BY 1, 2, 3, 4, 5, 6
  ORDER BY 1, 2, 3, 4, 5, 6;

-- One statement trigger per kind of change: the changed rows of the statement (its transition tables) give one new
-- delta row per number that changes; an update that changes none of the counted columns adds up to no change and
-- inserts nothing.
CREATE FUNCTION hub.operation_count_delta() RETURNS trigger
  LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
BEGIN
  IF TG_OP = 'INSERT' THEN
    INSERT INTO hub.operation_count_delta (wg_id, hour, type, state, error_code, operations)
      SELECT n.wg_id, date_bin(interval '1 hour', n.created_at, timestamptz '2000-01-01 00:00:00+00'), n.type, n.state,
        COALESCE(n.error_code, ''), count(*)
      FROM added n GROUP BY 1, 2, 3, 4, 5;
  ELSIF TG_OP = 'DELETE' THEN
    INSERT INTO hub.operation_count_delta (wg_id, hour, type, state, error_code, operations)
      SELECT o.wg_id, date_bin(interval '1 hour', o.created_at, timestamptz '2000-01-01 00:00:00+00'), o.type, o.state,
        COALESCE(o.error_code, ''), -count(*)
      FROM removed o GROUP BY 1, 2, 3, 4, 5;
  ELSE
    INSERT INTO hub.operation_count_delta (wg_id, hour, type, state, error_code, operations)
      SELECT x.wg_id, date_bin(interval '1 hour', x.created_at, timestamptz '2000-01-01 00:00:00+00'), x.type, x.state,
        COALESCE(x.error_code, ''), sum(x.d)
      FROM (SELECT o.wg_id, o.created_at, o.type, o.state, o.error_code, -1 AS d FROM before_rows o
        UNION ALL SELECT n.wg_id, n.created_at, n.type, n.state, n.error_code, 1 FROM after_rows n) x
      GROUP BY 1, 2, 3, 4, 5 HAVING sum(x.d) <> 0;
  END IF;
  RETURN NULL;
END
$$;
REVOKE ALL ON FUNCTION hub.operation_count_delta() FROM PUBLIC;
CREATE TRIGGER operation_count_delta AFTER INSERT ON hub.operation
  REFERENCING NEW TABLE AS added FOR EACH STATEMENT EXECUTE FUNCTION hub.operation_count_delta();
CREATE TRIGGER operation_count_delta_change AFTER UPDATE ON hub.operation
  REFERENCING OLD TABLE AS before_rows NEW TABLE AS after_rows FOR EACH STATEMENT
  EXECUTE FUNCTION hub.operation_count_delta();
CREATE TRIGGER operation_count_delta_delete AFTER DELETE ON hub.operation
  REFERENCING OLD TABLE AS removed FOR EACH STATEMENT EXECUTE FUNCTION hub.operation_count_delta();
ALTER TABLE hub.operation ENABLE ALWAYS TRIGGER operation_count_delta;
ALTER TABLE hub.operation ENABLE ALWAYS TRIGGER operation_count_delta_change;
ALTER TABLE hub.operation ENABLE ALWAYS TRIGGER operation_count_delta_delete;

-- One step of the job `analysis.operation_counts`: at most `p_rows` delta rows go into the numbers of their hour and
-- their day in one transaction, so a step stays short however many rows wait; the number of folded delta rows, or -1
-- when another fold holds the lock. The numbers of the states an operation only passes through reach 0 all the time:
-- the partial index `operation_count_empty` finds them.
CREATE FUNCTION hub.operation_count_fold(p_rows integer) RETURNS integer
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
        date_bin(make_interval(hours => w.hours), m.hour, timestamptz '2000-01-01 00:00:00+00') AS start,
        m.type, m.state, m.error_code, sum(m.operations) AS operations
      FROM moved m CROSS JOIN (VALUES (1), (24)) AS w (hours)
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
REVOKE ALL ON FUNCTION hub.operation_count_fold(integer) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION hub.operation_count_fold(integer) TO {writer};

REVOKE ALL ON hub.operation_count FROM PUBLIC;
GRANT SELECT ON hub.operation_count TO {writer};
REVOKE ALL ON hub.operation_count_delta FROM PUBLIC;
GRANT SELECT ON hub.operation_count_delta TO {writer};
