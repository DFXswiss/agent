-- 20261219054002_subscription_course: the stored course of "net free" per user and range of the chart, computed by the job subscriptions.courses outside the request (ADR-091 section 3c, amendment of 2026-12-19; ADR-1191, V11)
--
-- `GET /v1/me/subscriptions/summary` computed the course of the chart "net free" inside the request from one raw
-- sample per subscription and step: at 200 subscriptions over 90 days 72,000 rows of three jsonb values, whose read
-- alone took 275 to 303 ms and whose computation 0.45 to 0.53 s (violation V11 of `docs/platform/hub-call-inventory.md`;
-- 1.6 to 2.6 s for the read at samples every 15 minutes). The course leaves the request path (Priority 1 owner rule);
-- the route only reads what the job stored and writes nothing:
--
-- - `subscription_course`: per user and range of the page (`range_id`, `agent_hub.subscriptions.course.RANGES`) the
--   newest course the job computed - the window it covers (`since`, `until`, `step`), its time (`computed_at`, the
--   answer's `as_of`), the digest of the rows it was computed from (`rows_digest`, `course.digest`) and the chart of
--   each variant of the switch "Fable" (`general`, `fable`), as `summary.course_charts` gives them. For a user shown
--   token files also `parts`: per subscription its figure and whether it was measured in each step
--   (`course.pack`), from which a read whose keys of the sealed names fold a token file into the record of its name
--   (ADR-091 section 3e) builds that read's course; the keys themselves are never stored. It is derived: the job
--   computes it again from the samples (`subscription_sample`, `operator_sample`) and replaces it.
-- - `subscription_course_failure`: per user and range the failures of the job's computation since its last course
--   (`failures`, the newest at `failed_at`): the job waits longer after each before it tries again, and the answer
--   says so (`course.failed`). A course stored sets `failures` back to 0.
--
-- Neither table keeps a copy of what it overwrites: the course is derived again from the samples, and a failure count
-- is passing (both `EXEMPT` in `agent_hub.storage.history`). The removal of an account deletes its rows
-- (`agent_hub.auth.jobs.USER_ROWS`); the key to its principal deletes with it a row the job stored meanwhile. Every
-- commit is a normal, durable one. Every change is additive: the previous hub code starts on this schema and never
-- reads the new tables.

CREATE TABLE hub.subscription_course (
  user_id     uuid        NOT NULL REFERENCES hub.principal (id) ON DELETE CASCADE,
  range_id    text        NOT NULL CHECK (range_id IN ('1h', '5h', '24h', '7d', '30d', '90d')),
  since       timestamptz NOT NULL,
  until       timestamptz NOT NULL,
  step        integer     NOT NULL CHECK (step >= 300),
  computed_at timestamptz NOT NULL,
  rows_digest text        NOT NULL CHECK (rows_digest ~ '^[0-9a-f]{{64}}$'),
  general     jsonb       NOT NULL CHECK (jsonb_typeof(general) = 'object'),
  fable       jsonb       NOT NULL CHECK (jsonb_typeof(fable) = 'object'),
  parts       bytea,
  PRIMARY KEY (user_id, range_id),
  CHECK (since < until)
);

CREATE TABLE hub.subscription_course_failure (
  user_id   uuid        NOT NULL REFERENCES hub.principal (id) ON DELETE CASCADE,
  range_id  text        NOT NULL CHECK (range_id IN ('1h', '5h', '24h', '7d', '30d', '90d')),
  failed_at timestamptz NOT NULL,
  failures  integer     NOT NULL CHECK (failures >= 0),
  PRIMARY KEY (user_id, range_id)
);

REVOKE ALL ON hub.subscription_course FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE, DELETE ON hub.subscription_course TO {writer};
REVOKE ALL ON hub.subscription_course_failure FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE, DELETE ON hub.subscription_course_failure TO {writer};
