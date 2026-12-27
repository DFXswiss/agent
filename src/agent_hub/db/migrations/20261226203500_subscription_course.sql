-- 20261226203500_subscription_course: the steps of the course of "net free" as one packed row per subscription, owner (device and token file) and step length, moved from the step tables
-- requires: 20261226121933_subscription_step_repair
--
-- The step tables of 20261224091001_subscription_step hold one row per subscription, step length and step: a page of
-- the course of `GET /v1/me/subscriptions/summary` read up to 362 index entries per subscription, spread over the pages
-- of the key as the samples arrived. Several requests at once right after a restart of the database with an empty disk
-- cache read them from the disk at the same time and went over 100 ms (V11, ADR-1191). These tables hold the same
-- values packed (ADR-3046):
--
-- - `subscription_course`: one row per record, step length and owner. Element `k` (from 1) of its arrays is the step
--   that starts at `since + (k - 1) * step`: `at` the time of the newest sample of that record and owner before the
--   step's end, `general` and `fable` the figure it gives then with the switch "Fable" off and on (null: no figure) -
--   the columns of a row of `subscription_step`. An element with `at` null has no value (no row before). The first and
--   the last element hold one. The rows go with their record.
-- - `operator_course`: the same per device, token file (`label`) and step length, with `read` per element (a read
--   sample beats a newer one of a device that never read the file).
--
-- `hub.course_merge` merges the steps of a sample into a row by the rule of the step tables: an element takes only a
-- sample that is not older than the one it holds (`read` first for a token file; `reset`: whatever the sample gives,
-- for the steps of a replaced read sample), and the elements before `kept`, the oldest step the length keeps, go.
-- `hub.course_changes` says whether a merge changes the row, so the same sample with the same figures rewrites none.
-- The writers (`agent_hub.subscriptions.steps`) keep their semantics; only the place of a value changes.
--
-- The rows of the step tables move here in this transaction (the hub is stopped while a migration runs), grouped per
-- row in one pass of each table; a step without a row becomes a null element. The step tables are emptied then and
-- stay, unread and unwritten by this code, so the previous hub code still starts on this schema. That code reads only
-- them and its backfill does not run again (`subscription_step_fill` reads done): after a rollback to it the whole kept
-- course is empty, except the steps of new samples, until an operator resets the record and file part of that cursor as
-- 20261226121933_subscription_step_repair does (ADR-3046, decision 5). Derived (rule E-66 class 3c): no
-- history. One index per table, the primary key; the arrays of a row are stored together (TOAST), so a page of the
-- course reads a few blocks per subscription. Autovacuum by fixed thresholds as for the step tables, sized for few rows
-- that each sample updates in place (one row of each length, its arrays rewritten in the TOAST table): the heap after
-- 1,000 dead rows and analyzed after 1,000 changes, the TOAST table after 5,000 dead chunks.

CREATE TABLE hub.subscription_course (
  credential_id uuid               NOT NULL REFERENCES hub.credential (id) ON DELETE CASCADE,
  step          integer            NOT NULL CHECK (step IN (300, 1800, 7200, 21600)),
  owner_id      uuid               NOT NULL,
  since         timestamptz        NOT NULL CHECK (extract(epoch FROM since) % step = 0),
  at            timestamptz[]      NOT NULL,
  general       double precision[] NOT NULL,
  fable         double precision[] NOT NULL,
  PRIMARY KEY (credential_id, step, owner_id),
  CHECK (array_ndims(at) = 1 AND array_lower(at, 1) = 1 AND at[1] IS NOT NULL AND at[cardinality(at)] IS NOT NULL),
  CHECK (cardinality(general) = cardinality(at) AND cardinality(fable) = cardinality(at))
) WITH (
  autovacuum_vacuum_scale_factor = 0,
  autovacuum_vacuum_threshold = 1000,
  autovacuum_vacuum_insert_scale_factor = 0,
  autovacuum_vacuum_insert_threshold = 1000,
  autovacuum_analyze_scale_factor = 0,
  autovacuum_analyze_threshold = 1000,
  toast.autovacuum_vacuum_scale_factor = 0,
  toast.autovacuum_vacuum_threshold = 5000
);

CREATE TABLE hub.operator_course (
  device_id uuid               NOT NULL,
  label     text               NOT NULL CHECK (label <> ''),
  step      integer            NOT NULL CHECK (step IN (300, 1800, 7200, 21600)),
  since     timestamptz        NOT NULL CHECK (extract(epoch FROM since) % step = 0),
  at        timestamptz[]      NOT NULL,
  read      boolean[]          NOT NULL,
  general   double precision[] NOT NULL,
  fable     double precision[] NOT NULL,
  PRIMARY KEY (device_id, label, step),
  CHECK (array_ndims(at) = 1 AND array_lower(at, 1) = 1 AND at[1] IS NOT NULL AND at[cardinality(at)] IS NOT NULL),
  CHECK (cardinality(read) = cardinality(at) AND cardinality(general) = cardinality(at)
    AND cardinality(fable) = cardinality(at))
) WITH (
  autovacuum_vacuum_scale_factor = 0,
  autovacuum_vacuum_threshold = 1000,
  autovacuum_vacuum_insert_scale_factor = 0,
  autovacuum_vacuum_insert_threshold = 1000,
  autovacuum_analyze_scale_factor = 0,
  autovacuum_analyze_threshold = 1000,
  toast.autovacuum_vacuum_scale_factor = 0,
  toast.autovacuum_vacuum_threshold = 5000
);

-- The merge of the elements `n_*` (from `n_since`) into the row `o_*` (from `o_since`; null: no row yet) of one length
-- (`length` seconds): per step the element of `n` where it has one and wins - always with `reset`, else where `o` has
-- none or holds a sample that is not newer, `(read, at)` compared (null `read`, a record's: true) -, else that of `o`.
-- The steps before `kept` go (null: none), and so do the steps without a value at both ends. `since` null: no value
-- is left. `read` is null when neither side has one (a record).
CREATE FUNCTION hub.course_merge(
  o_since timestamptz, o_at timestamptz[], o_read boolean[], o_general double precision[], o_fable double precision[],
  n_since timestamptz, n_at timestamptz[], n_read boolean[], n_general double precision[], n_fable double precision[],
  length integer, kept timestamptz, reset boolean,
  OUT since timestamptz, OUT at timestamptz[], OUT read boolean[], OUT general double precision[],
  OUT fable double precision[]
) LANGUAGE plpgsql IMMUTABLE AS $$
DECLARE
  size interval := make_interval(secs => length);
  o_n integer := CASE WHEN o_since IS NULL THEN 0 ELSE coalesce(cardinality(o_at), 0) END;
  n_n integer := CASE WHEN n_since IS NULL THEN 0 ELSE coalesce(cardinality(n_at), 0) END;
  files boolean := o_read IS NOT NULL OR n_read IS NOT NULL;
  lo timestamptz;
  hi timestamptz;
  t timestamptz;
  i integer;
  j integer;
  o_has boolean;
  n_has boolean;
  last integer := 0;
BEGIN
  IF o_n > 0 THEN
    lo := o_since;
    hi := o_since + size * (o_n - 1);
  END IF;
  IF n_n > 0 THEN
    lo := least(lo, n_since);
    hi := greatest(hi, n_since + size * (n_n - 1));
  END IF;
  IF kept IS NOT NULL THEN
    lo := greatest(lo, kept);
  END IF;
  at := '{}';
  general := '{}';
  fable := '{}';
  read := CASE WHEN files THEN '{}'::boolean[] END;
  t := lo;
  WHILE t <= hi LOOP
    i := CASE WHEN o_n > 0 THEN (extract(epoch FROM t - o_since) / length)::integer + 1 END;
    j := CASE WHEN n_n > 0 THEN (extract(epoch FROM t - n_since) / length)::integer + 1 END;
    o_has := i BETWEEN 1 AND o_n AND o_at[i] IS NOT NULL;
    n_has := j BETWEEN 1 AND n_n AND n_at[j] IS NOT NULL;
    IF n_has AND (reset OR NOT o_has
        OR (coalesce(o_read[i], true), o_at[i]) <= (coalesce(n_read[j], true), n_at[j])) THEN
      o_has := false;
    ELSIF o_has THEN
      n_has := false;
    END IF;
    IF since IS NULL AND NOT o_has AND NOT n_has THEN
      t := t + size;
      CONTINUE;
    END IF;
    IF since IS NULL THEN
      since := t;
    END IF;
    IF n_has THEN
      at := at || n_at[j];
      general := general || n_general[j];
      fable := fable || n_fable[j];
      IF files THEN
        read := read || coalesce(n_read[j], true);
      END IF;
      last := cardinality(at);
    ELSIF o_has THEN
      at := at || o_at[i];
      general := general || o_general[i];
      fable := fable || o_fable[i];
      IF files THEN
        read := read || coalesce(o_read[i], true);
      END IF;
      last := cardinality(at);
    ELSE
      at := at || NULL::timestamptz;
      general := general || NULL::double precision;
      fable := fable || NULL::double precision;
      IF files THEN
        read := read || NULL::boolean;
      END IF;
    END IF;
    t := t + size;
  END LOOP;
  IF since IS NULL THEN
    at := NULL;
    general := NULL;
    fable := NULL;
    read := NULL;
    RETURN;
  END IF;
  at := at[1:last];
  general := general[1:last];
  fable := fable[1:last];
  IF files THEN
    read := read[1:last];
  END IF;
END
$$;

-- Whether `course_merge` with the same arguments changes the row `o`: a step of it before `kept` goes, or an element of
-- `n` wins and differs from what the row holds there. It looks at the elements of `n` alone.
CREATE FUNCTION hub.course_changes(
  o_since timestamptz, o_at timestamptz[], o_read boolean[], o_general double precision[], o_fable double precision[],
  n_since timestamptz, n_at timestamptz[], n_read boolean[], n_general double precision[], n_fable double precision[],
  length integer, kept timestamptz, reset boolean
) RETURNS boolean LANGUAGE plpgsql IMMUTABLE AS $$
DECLARE
  o_n integer := coalesce(cardinality(o_at), 0);
  i integer;
  o_has boolean;
BEGIN
  IF o_since IS NULL OR (kept IS NOT NULL AND o_since < kept) THEN
    RETURN true;
  END IF;
  FOR j IN 1 .. coalesce(cardinality(n_at), 0) LOOP
    CONTINUE WHEN n_at[j] IS NULL;
    i := (extract(epoch FROM n_since - o_since) / length)::integer + j;
    o_has := i BETWEEN 1 AND o_n AND o_at[i] IS NOT NULL;
    IF NOT o_has THEN
      RETURN true;
    END IF;
    IF (reset OR (coalesce(o_read[i], true), o_at[i]) <= (coalesce(n_read[j], true), n_at[j]))
        AND (o_at[i], o_read[i], o_general[i], o_fable[i]) IS DISTINCT FROM
          (n_at[j], CASE WHEN o_read IS NULL THEN NULL ELSE coalesce(n_read[j], true) END, n_general[j], n_fable[j]) THEN
      RETURN true;
    END IF;
  END LOOP;
  RETURN false;
END
$$;

-- The rows of the step tables, packed: one pass of each table, grouped per row; the steps of a row in a hash of its
-- own, so a step without a row is a null element.
INSERT INTO hub.subscription_course (credential_id, step, owner_id, since, at, general, fable)
SELECT g.credential_id, g.step, g.owner_id, g.low, p.at, p.general, p.fable
FROM (
  SELECT s.credential_id, s.step, s.owner_id, min(s.ts) AS low, max(s.ts) AS high, array_agg(s.ts) AS ts,
    array_agg(s.at) AS ats, array_agg(s.general) AS generals, array_agg(s.fable) AS fables
  FROM hub.subscription_step s GROUP BY s.credential_id, s.step, s.owner_id
) g
CROSS JOIN LATERAL (
  SELECT array_agg(e.at ORDER BY t.ts) AS at, array_agg(e.general ORDER BY t.ts) AS general,
    array_agg(e.fable ORDER BY t.ts) AS fable
  FROM generate_series(g.low, g.high, make_interval(secs => g.step)) AS t(ts)
  LEFT JOIN unnest(g.ts, g.ats, g.generals, g.fables) AS e(ts, at, general, fable) ON e.ts = t.ts
) p;

INSERT INTO hub.operator_course (device_id, label, step, since, at, read, general, fable)
SELECT g.device_id, g.label, g.step, g.low, p.at, p.read, p.general, p.fable
FROM (
  SELECT s.device_id, s.label, s.step, min(s.ts) AS low, max(s.ts) AS high, array_agg(s.ts) AS ts,
    array_agg(s.at) AS ats, array_agg(s.read) AS reads, array_agg(s.general) AS generals, array_agg(s.fable) AS fables
  FROM hub.operator_step s GROUP BY s.device_id, s.label, s.step
) g
CROSS JOIN LATERAL (
  SELECT array_agg(e.at ORDER BY t.ts) AS at, array_agg(e.read ORDER BY t.ts) AS read,
    array_agg(e.general ORDER BY t.ts) AS general, array_agg(e.fable ORDER BY t.ts) AS fable
  FROM generate_series(g.low, g.high, make_interval(secs => g.step)) AS t(ts)
  LEFT JOIN unnest(g.ts, g.ats, g.reads, g.generals, g.fables) AS e(ts, at, read, general, fable) ON e.ts = t.ts
) p;

TRUNCATE hub.subscription_step, hub.operator_step;

REVOKE ALL ON hub.subscription_course FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE, DELETE ON hub.subscription_course TO {writer};
REVOKE ALL ON hub.operator_course FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE, DELETE ON hub.operator_course TO {writer};
REVOKE ALL ON FUNCTION hub.course_merge(timestamptz, timestamptz[], boolean[], double precision[], double precision[],
  timestamptz, timestamptz[], boolean[], double precision[], double precision[], integer, timestamptz, boolean)
  FROM PUBLIC;
GRANT EXECUTE ON FUNCTION hub.course_merge(timestamptz, timestamptz[], boolean[], double precision[],
  double precision[], timestamptz, timestamptz[], boolean[], double precision[], double precision[], integer,
  timestamptz, boolean) TO {writer};
REVOKE ALL ON FUNCTION hub.course_changes(timestamptz, timestamptz[], boolean[], double precision[],
  double precision[], timestamptz, timestamptz[], boolean[], double precision[], double precision[], integer,
  timestamptz, boolean) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION hub.course_changes(timestamptz, timestamptz[], boolean[], double precision[],
  double precision[], timestamptz, timestamptz[], boolean[], double precision[], double precision[], integer,
  timestamptz, boolean) TO {writer};
