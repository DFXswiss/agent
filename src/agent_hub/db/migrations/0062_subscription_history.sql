-- 0062_subscription_history: the course of every subscription's readings for the chart of "My subscriptions"
-- (ADR-091 section 3c; 02-data-model.md section 2.8; 2026-12-02).
--
-- "My subscriptions" shows per provider "net x% free": the mean of the one figure of its subscriptions, computed in
-- the browser only (ADR-091 section 3b: only the browser knows which rows are listed and which only to look at). To
-- show that figure over time the hub keeps what the browser computes it from, per subscription and measurement: the
-- reading and the hub's states (`state`, `fable_state`) as `GET /v1/me/subscriptions` gives them at that time.
--
-- - `subscription_sample`: one row per subscription record (the primary record and the further ones) and 5-minute
--   bucket of its measurement time (the newest measurement of the bucket wins; the devices measure every 15 minutes).
--   The row goes with its record.
-- - `operator_sample`: the same per token file of a platform device (its snapshot entry with its windows, from which
--   the answer computes its entry of `GET /v1/orgs/{{org}}/quotas`; the braces are doubled for
--   `agent_hub.db.migrate.compose`), per device, label and bucket.
--
-- Both are kept for 90 days, as the 5-minute rollups of the monitoring (job `subscriptions.prune_history`).
-- Every change is additive: the previous hub code starts on this schema and never reads the tables.

CREATE TABLE hub.subscription_sample (
  credential_id uuid        NOT NULL REFERENCES hub.credential (id) ON DELETE CASCADE,
  owner_id      uuid        NOT NULL,
  bucket        timestamptz NOT NULL,
  at            timestamptz NOT NULL,
  reading       jsonb       NOT NULL CHECK (jsonb_typeof(reading) = 'object'),
  state         jsonb       NOT NULL CHECK (jsonb_typeof(state) = 'object'),
  fable_state   jsonb       NOT NULL CHECK (jsonb_typeof(fable_state) = 'object'),
  PRIMARY KEY (credential_id, bucket),
  CHECK (bucket <= at)
);
CREATE INDEX subscription_sample_owner ON hub.subscription_sample (owner_id, bucket);
CREATE INDEX subscription_sample_bucket ON hub.subscription_sample (bucket);

CREATE TABLE hub.operator_sample (
  device_id uuid        NOT NULL,
  label     text        NOT NULL CHECK (label <> ''),
  bucket    timestamptz NOT NULL,
  at        timestamptz NOT NULL,
  entry     jsonb       NOT NULL CHECK (jsonb_typeof(entry) = 'object'),
  PRIMARY KEY (device_id, label, bucket),
  CHECK (bucket <= at)
);
CREATE INDEX operator_sample_bucket ON hub.operator_sample (bucket);

REVOKE ALL ON hub.subscription_sample FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE, DELETE ON hub.subscription_sample TO {writer};
REVOKE ALL ON hub.operator_sample FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE, DELETE ON hub.operator_sample TO {writer};
