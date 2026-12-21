-- 20261219174310_reports: the projections of the audit rows that the five reports of ADR-906 section 7 read (WM-12)
-- requires: 20261216091619_sprints
--
-- Every report figure of ADR-906 section 7 comes from a projection built from the audit rows; the job
-- `reports.project` (`agent_hub.reports.projection`) is the only writer of these tables, and `agent-hub reports-reset`
-- lets it compute them anew from `hub.audit` (class `projection` of 02-data-model.md section 2.10;
-- `hub.report_cursor` class `cursor`). Every column holds an ID, a code of a closed list, a number or a
-- time (02-data-model.md section 2.4.12); no name, no text (ADR-046).
--
-- - `hub.report_cursor`: the one row of how far the job read the chain (`seq`), when it last stepped (`stepped_at`,
--   which every report answers as `projected_at`) and when it last stood at the chain's head (`reached_at`; while it is
--   null - before the job first stood there and after a reset - every report answers `projected_at` null) and, while a
--   reset has begun and not ended, the time it began (`reset_at`; the job does not step while it is set).
-- - `hub.report_task`: per task what the audit said last of it, the state its next row changes.
-- - `hub.report_topic`: per topic, workgroup and quarter hour (UTC) the state at the end of that quarter: the tasks that
--   entered the topic and those that reached `completed` in it, both counted since the first row, and the number of
--   its tasks per status (`flow`, an object of counts keyed `<category>` or `<category>/<status_id>`).
-- - `hub.report_sprint_series`: per sprint, workgroup and quarter hour its tasks and its done tasks in the three units
--   of a board, and the seconds logged on its tasks.
-- - `hub.report_sprint`: per sprint and workgroup what it held at its start and its done tasks at its completion.
-- - `hub.report_scope_wg`: the workgroups that have rows of a topic or a sprint.
-- - `hub.report_worklog`: per work log booked on a sprint, that sprint and the task's workgroup, where a later void or
--   edit of the log takes its seconds back.
--
-- The nil UUID as `wg_id` of the two series tables is the sum over every workgroup of the scope.
--
-- Cost: six new tables and the cursor, empty at the migration; no existing table, row or lock of a request is touched.
-- The job fills them from the existing audit rows after the deploy, in steps of at most 500 applied rows, each a short
-- transaction of its own that takes no lock a request takes - no backfill in the migration and no long lock.
-- Nothing is deleted by a request or the job (E-66); the reset deletes these derived rows, which the audit keeps, and
-- the job computes them again.

CREATE TABLE hub.report_cursor (
  id         smallint    PRIMARY KEY CHECK (id = 1),
  seq        bigint      NOT NULL CHECK (seq >= 0),
  stepped_at timestamptz NOT NULL,
  reached_at timestamptz NULL,
  reset_at   timestamptz NULL
);

CREATE TABLE hub.report_task (
  task_id           uuid    PRIMARY KEY,
  wg_id             uuid    NOT NULL,
  topic_id          uuid    NULL,
  category          text    NULL CHECK (category IN ('todo', 'inProgress', 'completed')),
  status_id         uuid    NULL,
  sprint_id         uuid    NULL,
  points            integer NULL,
  estimate_seconds  bigint  NULL,
  remaining_seconds bigint  NULL,
  seq               bigint  NOT NULL CHECK (seq >= 1)
);
CREATE INDEX report_task_sprint ON hub.report_task (sprint_id) WHERE sprint_id IS NOT NULL;

CREATE TABLE hub.report_topic (
  topic_id uuid        NOT NULL,
  wg_id    uuid        NOT NULL,
  bucket   timestamptz NOT NULL,
  created  bigint      NOT NULL,
  resolved bigint      NOT NULL,
  flow     jsonb       NOT NULL CHECK (jsonb_typeof(flow) = 'object'),
  PRIMARY KEY (topic_id, wg_id, bucket)
);

CREATE TABLE hub.report_sprint_series (
  sprint_id      uuid        NOT NULL,
  wg_id          uuid        NOT NULL,
  bucket         timestamptz NOT NULL,
  tasks          bigint      NOT NULL,
  points         bigint      NOT NULL,
  seconds        bigint      NOT NULL,
  done_tasks     bigint      NOT NULL,
  done_points    bigint      NOT NULL,
  done_seconds   bigint      NOT NULL,
  logged_seconds bigint      NOT NULL,
  PRIMARY KEY (sprint_id, wg_id, bucket)
);

CREATE TABLE hub.report_sprint (
  sprint_id         uuid   NOT NULL,
  wg_id             uuid   NOT NULL,
  committed_tasks   bigint NOT NULL,
  committed_points  bigint NOT NULL,
  committed_seconds bigint NOT NULL,
  completed_tasks   bigint NULL,
  completed_points  bigint NULL,
  completed_seconds bigint NULL,
  PRIMARY KEY (sprint_id, wg_id)
);

CREATE TABLE hub.report_scope_wg (
  scope_id uuid NOT NULL,
  wg_id    uuid NOT NULL,
  PRIMARY KEY (scope_id, wg_id)
);

CREATE TABLE hub.report_worklog (
  worklog_id uuid PRIMARY KEY,
  sprint_id  uuid NOT NULL,
  wg_id      uuid NOT NULL
);

REVOKE ALL ON hub.report_cursor, hub.report_task, hub.report_topic, hub.report_sprint_series, hub.report_sprint,
  hub.report_scope_wg, hub.report_worklog FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.report_cursor TO {writer};
GRANT SELECT, INSERT, UPDATE, DELETE ON hub.report_task, hub.report_topic, hub.report_sprint_series,
  hub.report_sprint, hub.report_scope_wg, hub.report_worklog TO {writer};
