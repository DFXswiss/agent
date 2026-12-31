-- 20261231083319_measuring_standstill: since when and why a measuring run stands still, and its notice (ADR-2852)
-- requires: 20261226105500_measuring_runs
-- requires: 20261221150000_deploy_attention
--
-- `hub.measuring_run` says when a run under way stands still (`agent_hub.measuring.standstill`): `stands_since` is when
-- something moved it last, `stands_at` when the hub noticed, `stands_why` why, as far as the hub knew then. The job
-- `measuring.standstill` empties the three once the run moved again or ended; `hub.row_history` keeps them (rule E-66).
-- `measuring_run_standing` holds the runs that stand still, so the job finds one that ended meanwhile.
-- `hub.notification.kind` takes `measuring.standstill`, told once per standstill to one person; the check is replaced
-- NOT VALID like every earlier change of the kind list, reading the kinds the check admits in the database it runs on
-- (as 20261221150000_deploy_attention does).
-- Additive: the previous hub code neither reads nor writes the columns.

ALTER TABLE hub.measuring_run
  ADD COLUMN stands_since timestamptz,
  ADD COLUMN stands_at    timestamptz,
  ADD COLUMN stands_why   text CHECK (stands_why IN ('not_planned', 'not_published', 'no_task', 'no_device',
                                                     'checks_first', 'not_started', 'not_placed', 'unknown')),
  ADD CONSTRAINT measuring_run_stands CHECK (num_nonnulls(stands_since, stands_at, stands_why) IN (0, 3));
CREATE INDEX measuring_run_standing ON hub.measuring_run (id) WHERE stands_at IS NOT NULL;

DO $kinds$
DECLARE
  admitted text;
BEGIN
  SELECT string_agg(quote_literal(kind), ', ' ORDER BY kind) INTO STRICT admitted FROM (
    SELECT named[1] AS kind
      FROM pg_constraint c, regexp_matches(pg_get_constraintdef(c.oid), '''([a-z_.]+)''::text', 'g') AS named
     WHERE c.conrelid = 'hub.notification'::regclass AND c.conname = 'notification_kind_check'
    UNION
    SELECT 'measuring.standstill'
  ) kinds;
  ALTER TABLE hub.notification DROP CONSTRAINT notification_kind_check;
  EXECUTE 'ALTER TABLE hub.notification ADD CONSTRAINT notification_kind_check CHECK (kind IN (' || admitted
    || ')) NOT VALID';
END
$kinds$;
