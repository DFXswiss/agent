-- 20270101104500_ops_source_registration: what an operations source has, and the passed tests of a run (ADR-4755)
-- requires: 20261231121540_ops_sources
--
-- - `ops_source.log_store`: whether a hub environment has a log store; without one it gets no row `log_access`. NULL is a
--   source registered before this migration or by the hub before it, which has that row.
-- - `ops_source.interval_seconds`: how often the live tests run; their result counts for three of it, at most 26 hours.
--   NULL is a source registered as above, whose result counts for 26 hours.
-- - `ops_report.passed_tests`: the single tests of the newest run that passed. The failed ones stand in `value`, which
--   the history keeps; the next run carries the passed ones again, so a replaced list of them is not kept, like the
--   figures of a `host`. NULL for every result whose report named no single test.
--
-- Additive: three columns without a default, no row changes. The previous hub code writes none of them; a report it
-- stores leaves `passed_tests` as it is until the next report the new code stores.

ALTER TABLE hub.ops_source
  ADD COLUMN log_store boolean,
  ADD COLUMN interval_seconds integer CHECK (interval_seconds BETWEEN 60 AND 86400),
  ADD CONSTRAINT ops_source_log_store CHECK (kind = 'hub_env' OR log_store IS NULL),
  ADD CONSTRAINT ops_source_interval CHECK (kind = 'live_tests' OR interval_seconds IS NULL);

ALTER TABLE hub.ops_report
  ADD COLUMN passed_tests jsonb CHECK (jsonb_typeof(passed_tests) = 'array'),
  ADD CONSTRAINT ops_report_passed_tests CHECK (kind = 'live_tests' OR passed_tests IS NULL);
