-- 20261231114500_alert_state: the states of the platform's alert rules and the past values their windows need
--
-- The hub evaluates the alert rules of the operator's monitoring itself and shows them to the platform's admins
-- (ADR-4754); it sends nothing. The job `alerts.evaluate` alone writes both tables, `GET /v1/platform/alerts` reads the
-- first one as it is stored (KONZEPT E-101).
--
-- `hub.alert_state` holds one row per rule (`labels` `{}`) and one per series of a rule that was ever not in order.
-- `listed` marks the rows the list shows, `rank` their place. From `stale_at` on a row counts as unknown: the job did not
-- evaluate it again. A series that is in order again keeps its row (E-66). Nothing here names a device: a label `device`
-- holds its ID.
--
-- `hub.alert_input` holds the measured values a rule compares over time, one per series and measurement. They are working
-- values, not a history, so the job removes them once the longest window of their metric has passed.
--
-- Both tables are derived, so no export carries them. Additive: the previous hub code starts on this schema and never
-- reads the new tables.

CREATE TABLE hub.alert_state (
  rule         text             NOT NULL CHECK (length(rule) BETWEEN 1 AND 64),
  labels       jsonb            NOT NULL CHECK (jsonb_typeof(labels) = 'object'),
  state        text             NOT NULL CHECK (state IN ('ok', 'pending', 'firing', 'no_data')),
  rank         smallint         NOT NULL CHECK (rank BETWEEN 0 AND 4),
  listed       boolean          NOT NULL,
  since        timestamptz      NOT NULL,
  value        double precision NULL,
  reason       text             NULL CHECK (length(reason) BETWEEN 1 AND 64),
  evaluated_at timestamptz      NOT NULL,
  stale_at     timestamptz      NOT NULL,
  PRIMARY KEY (rule, labels),
  CHECK (stale_at > evaluated_at),
  CHECK (state <> 'no_data' OR reason IS NOT NULL)
);
CREATE INDEX alert_state_list ON hub.alert_state (rank, rule, labels) WHERE listed;

CREATE TABLE hub.alert_input (
  metric text             NOT NULL CHECK (length(metric) BETWEEN 1 AND 128),
  at     timestamptz      NOT NULL,
  labels jsonb            NOT NULL CHECK (jsonb_typeof(labels) = 'object'),
  value  double precision NOT NULL,
  PRIMARY KEY (metric, at, labels)
);

REVOKE ALL ON hub.alert_state, hub.alert_input FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.alert_state TO {writer};
GRANT SELECT, INSERT, DELETE ON hub.alert_input TO {writer};
