-- 20261219175412_metric_latest: the newest sample of every device, VM and work VM, kept by the hub as it stores the samples
-- requires: 20261219132049_wg_merge_constraints
--
-- `GET /v1/platform/fleet` (`agent_hub.platform.fleet`) lists every work VM sampled within the last 15 minutes and its
-- newest state. It found them in the raw samples (`DISTINCT ON (entity_id)` over every sample of that window), which at
-- 300 devices, 750 VMs and 1,500 work and CI VMs each sampled every 15 s read about 150,000 rows per statement and took
-- 107 to 119 ms on a work VM with 4 cores (rule E-87, ADR-1191). `metric_latest` holds one row per sampled entity: the
-- time of its newest sample (the key of that row in `hub.metric_sample`), its device, the session of a work VM and its
-- state. The outbox handler of `metrics` (`agent_hub.outbox.handlers_metrics.LATEST`) keeps it in the transaction of
-- the samples; an older sample never replaces a newer row, so samples that arrive late or twice change nothing
-- (`WHERE metric_latest.ts < EXCLUDED.ts`). `metric_latest_recent` finds the entities of a kind sampled since a time.
-- A row is never deleted (KONZEPT E-66): an entity that sends no more samples keeps its last row, which the readers
-- judge by `ts`.
--
-- Back-fill: the newest raw sample of every entity the raw table holds (the raw retention, 7 h). The hub is stopped
-- while it migrates (runbooks/platform-release.md steps 4 and 5), so no request waits for this statement.

CREATE TABLE hub.metric_latest (
  entity_kind text        NOT NULL,
  entity_id   text        NOT NULL,
  ts          timestamptz NOT NULL,
  device_id   uuid        NOT NULL,
  session_id  uuid        NULL,
  state       text        NOT NULL,
  PRIMARY KEY (entity_kind, entity_id)
);
CREATE INDEX metric_latest_recent ON hub.metric_latest (entity_kind, ts) INCLUDE (entity_id, device_id, session_id, state);

INSERT INTO hub.metric_latest (entity_kind, entity_id, ts, device_id, session_id, state)
  SELECT DISTINCT ON (entity_kind, entity_id) entity_kind, entity_id, ts, device_id, session_id, state
  FROM hub.metric_sample ORDER BY entity_kind, entity_id, ts DESC;

REVOKE ALL ON hub.metric_latest FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.metric_latest TO {writer};
