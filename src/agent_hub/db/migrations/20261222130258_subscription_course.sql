-- 20261222130258_subscription_course: Each record's and token file's part in the course of net free per step of the web, prepared by a job and read by the summary
-- requires: 0062_subscription_history
--
-- ADR-1191 section 4 (a result prepared in the background and stored, which the call only reads): at 200 subscriptions
-- over 90 days the course of `GET /v1/me/subscriptions/summary` took 2.5 to 3.5 s per request on one core, its read of
-- the 72,200 samples alone about 1 s. The job `subscriptions.prepare_courses` (`agent_hub.subscriptions.prepared`)
-- now keeps, per series and step of the web, each step's part of the series in its line's total
-- (`agent_hub.subscriptions.summary.series_steps`); the request reads the series of its rows and computes the lines
-- (`agent_hub.subscriptions.courses`).
--
-- `subscription_course_series`: one row per series - a record as its owner is shown it (`r:<record>`), a shared record
-- as another owner's caller is shown it (`a:<record>`, every sample of the record) or a token file as an operator is
-- shown it (`f:<user>:<label>`) - and step (300, 1800, 7200 or 21600 s), over the longest range of the step and two
-- steps before it:
-- `since` the start of its first step, `prepared_at` the time of its last preparation, and per step one byte `codes`
-- (0 no sample, 1 a sample, 2 a fresh measurement) and one double per variant in `general` and `fable` (NaN: no
-- figure). `scope`: what the series was computed for - of a record's series the record's owner at its preparation (it
-- holds only the samples stored under that owner, as the request read them before), `*` of a shared record's series of
-- every sample, of a token file's series the
-- fingerprint of the (organization, device) pairs that list the file for the operator at its preparation; a pass whose
-- scope differs computes the series again over its whole window, since no sample marks such a change, and a request
-- reads no series of another scope. `redo_from`: the earliest step a pass found to compute again (a sample stored
-- late) but left over its budget, so a later pass does it without reading that sample again; null once done.
-- Replaced by the next pass, derived from the samples, which
-- stay (rule E-66: `agent_hub.storage.history.EXEMPT`, class 3c, as `task_attention`); in no export.
-- Every pass updates every series. `fillfactor` 50 leaves room on each page for the next version of its rows, so the
-- update stays on the page (no new index entry) and a later read of the page removes the versions before it, without
-- a vacuum: the table keeps its pages over any number of passes, and the job's page of the series
-- (`agent_hub.subscriptions.prepared.KNOWN`) and the request's read of its series read the same pages (V11). The
-- thresholds vacuum the table and its TOAST table (the parts too long to stay in the row) after 10,000 updated rows,
-- about one or two passes at 1,000 records, instead of a fifth of the table.
--
-- `subscription_course_pass`: one row: the hub's time of the last pass, the database's time it began (`seen_at`, the
-- clock of `stored_at`), whether every series with samples was prepared, and the hub's time of the last pass that
-- prepared every series with samples (`filled_at`, null before the first): the time of a course none of whose rows has
-- a series (a caller whose subscriptions never had a sample).
--
-- `stored_at` of `subscription_sample` and `operator_sample`: when a sample was stored (the database's clock), so a pass
-- reads only what was stored since the last one, page by page along the index of `stored_at` and the primary key (a
-- bounded read per statement, also after passes that failed for a long time). The existing rows read `-infinity` (a
-- constant default, no rewrite of the table): the first pass prepares every series anyway, and a pass never reads them
-- as new. Additive: an older hub never writes or reads it, and its insert takes the default `now()`. The two indexes of
-- `stored_at` are built by the next migration, `20261223001407_subscription_course_indexes`, without a transaction and
-- concurrently: built here they held the lock of `ALTER TABLE` on both tables for the whole build (4,504 ms at 2.88
-- million samples on one core), blocking every writer of a sample.

CREATE TABLE hub.subscription_course_series (
  series       text        NOT NULL CHECK (series ~ '^(r|a|f):'),
  step         integer     NOT NULL CHECK (step IN (300, 1800, 7200, 21600)),
  since        timestamptz NOT NULL,
  prepared_at  timestamptz NOT NULL,
  codes        bytea       NOT NULL,
  general      bytea       NOT NULL CHECK (octet_length(general) = 8 * octet_length(codes)),
  fable        bytea       NOT NULL CHECK (octet_length(fable) = 8 * octet_length(codes)),
  scope        text        NOT NULL,
  redo_from    timestamptz,
  PRIMARY KEY (series, step)
) WITH (
  fillfactor = 50,
  autovacuum_vacuum_scale_factor = 0,
  autovacuum_vacuum_threshold = 10000,
  toast.autovacuum_vacuum_scale_factor = 0,
  toast.autovacuum_vacuum_threshold = 10000
);

CREATE TABLE hub.subscription_course_pass (
  id           integer     PRIMARY KEY CHECK (id = 1),
  prepared_at  timestamptz NOT NULL,
  seen_at      timestamptz NOT NULL,
  discovered   boolean     NOT NULL,
  filled_at    timestamptz
);

ALTER TABLE hub.subscription_sample ADD COLUMN stored_at timestamptz NOT NULL DEFAULT '-infinity';
ALTER TABLE hub.subscription_sample ALTER COLUMN stored_at SET DEFAULT now();
ALTER TABLE hub.operator_sample ADD COLUMN stored_at timestamptz NOT NULL DEFAULT '-infinity';
ALTER TABLE hub.operator_sample ALTER COLUMN stored_at SET DEFAULT now();

REVOKE ALL ON hub.subscription_course_series, hub.subscription_course_pass FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.subscription_course_series, hub.subscription_course_pass TO {writer};
