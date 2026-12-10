-- 0106_production_logs: production logs (Loki) for platform sessions through the hub (ADR-775; 02-data-model.md
-- section 2.7).
--
-- `logs_release` names the workgroups whose sessions may query the production logs with the hub's own read login
-- (the operation `loki.query`). A workgroup is released only while its row has `enabled` true: nothing is released by
-- default (no row). An admin of the workgroup's organization switches the release on and off; the row stays and names
-- who made the last change and when (`set_by`, `set_at`), because the hub never deletes what it received (rule E-66).
--
-- `log_query` is the hub's record of every query it ran for a session (one row per attempt of an operation): who asked
-- (task, session, task owner, the person of the turn, the device), the workgroup, the time range, the LogQL text, the
-- limit and direction, the outcome and the number of entries the log store answered - never a log line, a label value
-- or any other part of the result, which the hub only relays in memory. The `loki.read` row of the audit chain names
-- the same attempt with its metadata and the SHA-256 of the query text, so the text cannot be changed unnoticed.
-- The rows count the bounds of ADR-775 section 5 (queries in flight and per minute).
--
-- Every change is additive: the previous hub code starts on this schema and ignores the new tables.

CREATE TABLE hub.logs_release (
  wg_id   uuid        PRIMARY KEY,
  org_id  uuid        NOT NULL,
  enabled boolean     NOT NULL,
  set_by  uuid        NOT NULL,
  set_at  timestamptz NOT NULL
);
CREATE INDEX logs_release_org ON hub.logs_release (org_id);

CREATE TABLE hub.log_query (
  operation_id uuid        NOT NULL,
  attempt      integer     NOT NULL CHECK (attempt BETWEEN 1 AND 4),
  org_id       uuid        NOT NULL,
  wg_id        uuid        NOT NULL,
  task_id      uuid        NOT NULL,
  session_id   uuid        NOT NULL,
  owner_id     uuid        NOT NULL,
  triggered_by uuid        NULL,
  device_id    uuid        NOT NULL,
  logql        text        NOT NULL CHECK (char_length(logql) BETWEEN 1 AND 2048),
  range_start  timestamptz NOT NULL,
  range_end    timestamptz NOT NULL CHECK (range_end > range_start),
  row_limit    integer     NOT NULL CHECK (row_limit BETWEEN 1 AND 1000),
  direction    text        NOT NULL CHECK (direction IN ('backward', 'forward')),
  outcome      text        NULL CHECK (outcome IN ('ok', 'params_invalid', 'upstream_error', 'timeout')),
  entries      integer     NULL CHECK (entries >= 0),
  started_at   timestamptz NOT NULL,
  finished_at  timestamptz NULL,
  PRIMARY KEY (operation_id, attempt),
  CHECK ((outcome IS NULL) = (finished_at IS NULL)),
  CHECK ((outcome IS NULL) = (entries IS NULL))
);
CREATE INDEX log_query_wg ON hub.log_query (wg_id, started_at DESC, operation_id DESC);
CREATE INDEX log_query_owner ON hub.log_query (owner_id, started_at DESC);
CREATE INDEX log_query_task ON hub.log_query (task_id, started_at DESC);
CREATE INDEX log_query_open ON hub.log_query (started_at) WHERE finished_at IS NULL;

REVOKE ALL ON hub.logs_release, hub.log_query FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.logs_release TO {writer};
GRANT SELECT, INSERT, UPDATE ON hub.log_query TO {writer};
