-- 20261224091003_subscription_step_fill: the cursor of the one-time backfill of the step tables from the kept samples
--
-- The step tables of migration 20261224091001_subscription_step fill from the next sample on. The samples kept before
-- (`hub.subscription_sample`, `hub.operator_sample`, 90 days) get their steps from the job `subscriptions.fill_steps`
-- (`agent_hub.subscriptions.steps.fill`): bounded steps, each in its own transaction, every record first and then every
-- token file of a device, with the write path's own function. This table is its cursor - one row, written by the job's
-- first pass (no row: the backfill has not started; it is hub-wide state, not exported, so a restore's empty target
-- starts the backfill again, which writes the rows the restore holds already):
--
-- - `record_id`, `record_bucket`: the record in progress and the bucket of its last sample done (null: none of it yet);
--   `records_done` once every record is done;
-- - `device_id`, `label`, `file_bucket`: the same for the token files, with `file_read` the bucket of the newest read
--   sample of the file done (a read sample beats a newer one never read, so the next step needs it); `done` once every
--   one is, after which a pass of the job reads only this row.
--
-- Each step moves the cursor in the transaction of the rows it wrote, so a step that fails is done again and a stopped
-- hub goes on after the last step done.

CREATE TABLE hub.subscription_step_fill (
  id            smallint    PRIMARY KEY CHECK (id = 1),
  record_id     uuid        NULL,
  record_bucket timestamptz NULL,
  records_done  boolean     NOT NULL DEFAULT false,
  device_id     uuid        NULL,
  label         text        NULL,
  file_bucket   timestamptz NULL,
  file_read     timestamptz NULL,
  done         boolean     NOT NULL DEFAULT false
);

REVOKE ALL ON hub.subscription_step_fill FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE, DELETE ON hub.subscription_step_fill TO {writer};
