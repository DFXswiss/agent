-- 20261224090005_subscription_step: each sample writes the figure of its subscription at the end of every step it is the newest sample before, per step length of the course (300, 1800, 7200, 21600 s), unread until the summary reads it
--
-- The course of "net free" (`GET /v1/me/subscriptions/summary`, ADR-091 section 3c) needs per subscription and step the
-- figure of the newest sample before the step's end, evaluated at that end. These tables keep it per step length of the
-- chart's ranges - 300 s (`24h`), 1800 s (`7d`), 7200 s (`30d`) and 21600 s (`90d`), the lengths of
-- `device_capacity_step` - so the read takes stored rows instead of every sample (slice 1 of 3: written, not read).
--
-- - `subscription_step`: one row per record, step length, step (`ts`, a multiple of the length since the epoch) and
--   owner (an own record reads its owner's course; a former owner's rows stay apart). `at` is the time of the newest
--   sample of that record and owner before the step's end, `general` and `fable` the figure it gives then with the
--   switch "Fable" off and on (`agent_hub.subscriptions.summary.sample_free`, before the row's verdict; null: no
--   figure). The rows go with their record.
-- - `operator_step`: the same per device and token file (`label`), with `read`: whether that sample read the file (a
--   read sample beats a newer one of a device that never read it, as the page keeps the newest read).
--
-- The sample-insert transaction writes them (`agent_hub.subscriptions.steps`): a row takes only a sample that is not
-- older than the one it holds. Each length keeps its range and two lead steps (`steps.KEPT`); older rows are removed
-- by the next sample of the subscription and by the job `subscriptions.prune_steps` (a bounded batch of records and
-- devices per pass), so the tables stay flat through the retention. Derived (rule E-66 class 3c): no history.
--
-- One index per table, the primary key, covering the payload, so the read is an index-only scan; autovacuum runs
-- after fixed numbers of changed and inserted rows instead of a share of the table, so the visibility map stays
-- current while samples keep arriving (storage parameters only, as 0107_context_chunk_autovacuum).

CREATE TABLE hub.subscription_step (
  credential_id uuid             NOT NULL REFERENCES hub.credential (id) ON DELETE CASCADE,
  step          integer          NOT NULL CHECK (step IN (300, 1800, 7200, 21600)),
  ts            timestamptz      NOT NULL CHECK (extract(epoch FROM ts) % step = 0),
  owner_id      uuid             NOT NULL,
  at            timestamptz      NOT NULL,
  general       double precision NULL,
  fable         double precision NULL,
  PRIMARY KEY (credential_id, step, ts, owner_id) INCLUDE (at, general, fable),
  CHECK (at < ts + make_interval(secs => step))
) WITH (
  autovacuum_vacuum_scale_factor = 0,
  autovacuum_vacuum_threshold = 1000,
  autovacuum_vacuum_insert_scale_factor = 0,
  autovacuum_vacuum_insert_threshold = 1000,
  autovacuum_analyze_scale_factor = 0,
  autovacuum_analyze_threshold = 50000
);

CREATE TABLE hub.operator_step (
  device_id uuid             NOT NULL,
  label     text             NOT NULL CHECK (label <> ''),
  step      integer          NOT NULL CHECK (step IN (300, 1800, 7200, 21600)),
  ts        timestamptz      NOT NULL CHECK (extract(epoch FROM ts) % step = 0),
  at        timestamptz      NOT NULL,
  read      boolean          NOT NULL,
  general   double precision NULL,
  fable     double precision NULL,
  PRIMARY KEY (device_id, label, step, ts) INCLUDE (at, read, general, fable),
  CHECK (at < ts + make_interval(secs => step))
) WITH (
  autovacuum_vacuum_scale_factor = 0,
  autovacuum_vacuum_threshold = 1000,
  autovacuum_vacuum_insert_scale_factor = 0,
  autovacuum_vacuum_insert_threshold = 1000,
  autovacuum_analyze_scale_factor = 0,
  autovacuum_analyze_threshold = 50000
);

REVOKE ALL ON hub.subscription_step FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE, DELETE ON hub.subscription_step TO {writer};
REVOKE ALL ON hub.operator_step FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE, DELETE ON hub.operator_step TO {writer};
