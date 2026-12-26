-- 20261226092037_subscription_step_gap: the samples whose steps a request wrote only near the sample, for the job subscriptions.fill_gaps
-- requires: 20261224091001_subscription_step
--
-- Every kept sample writes the steps of the course it changes (`agent_hub.subscriptions.steps`, migration
-- 20261224091001_subscription_step). After a gap that is every kept step since the sample before it: up to 1,352 per
-- record or token file, so a snapshot of ten token files after 90 days without a sample took up to 246 ms inside
-- `POST /v1/device/outbox` (ADR-1191: 100 ms per call). The request now writes only the steps of each length near its
-- sample (`steps.LIVE` on each side of the step that holds it) and names the sample here when it changes more; the job
-- `subscriptions.fill_gaps` (`steps.fill_gap`) then writes every step of that sample with the write path's own function,
-- one sample per transaction, outside every request, and deletes the row in the same transaction.
--
-- - `subscription_step_gap`: a record's sample (`credential_id`, `bucket`: the key of `hub.subscription_sample`). The
--   row goes with its record.
-- - `operator_step_gap`: a device's sample of a token file (`device_id`, `label`, `bucket`: the key of
--   `hub.operator_sample`).
--
-- A row names a bucket, not one measurement: the job takes the sample the bucket holds when it runs, so a newer
-- measurement of the bucket is the one completed, and a bucket without a sample any more (pruned, its record or user
-- deleted) only loses its row. A step of the job holds its row's lock from its first statement to its commit: the
-- deletion of an orphaned registration deletes the rows of the user's samples first (`agent_hub.auth.jobs.USER_ROWS`),
-- so it waits for a step of one of them and then sees its steps. Derived (rule E-66 class 3c): no history; the export
-- carries the rows with the samples they name, so a restored hub completes the same steps.
--
-- IDs and times only.

CREATE TABLE hub.subscription_step_gap (
  credential_id uuid        NOT NULL REFERENCES hub.credential (id) ON DELETE CASCADE,
  bucket        timestamptz NOT NULL,
  PRIMARY KEY (credential_id, bucket)
);

CREATE TABLE hub.operator_step_gap (
  device_id uuid        NOT NULL,
  label     text        NOT NULL CHECK (label <> ''),
  bucket    timestamptz NOT NULL,
  PRIMARY KEY (device_id, label, bucket)
);

REVOKE ALL ON hub.subscription_step_gap FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE, DELETE ON hub.subscription_step_gap TO {writer};
REVOKE ALL ON hub.operator_step_gap FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE, DELETE ON hub.operator_step_gap TO {writer};
