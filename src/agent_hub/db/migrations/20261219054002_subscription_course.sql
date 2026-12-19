-- 20261219054002_subscription_course: the stored course of "net free" per user and range of the chart, computed by the job subscriptions.courses outside the request (ADR-091 section 3c, amendment of 2026-12-19; ADR-1191, V11)
--
-- `GET /v1/me/subscriptions/summary` computed the course of the chart "net free" inside the request from one raw
-- sample per subscription and step: at 200 subscriptions over 90 days 72,000 rows of three jsonb values, whose read
-- alone took 275 to 303 ms and whose computation 0.45 to 0.53 s (violation V11 of `docs/platform/hub-call-inventory.md`;
-- 1.6 to 2.6 s for the read at samples every 15 minutes). The course leaves the request path (Priority 1 owner rule):
--
-- - `subscription_course`: per user and range of the page (`range_id`, `agent_hub.subscriptions.course.RANGES`) the
--   newest course the job computed - the window it covers (`since`, `until`, `step`), its time (`computed_at`, the
--   answer's `as_of`), the digest of the rows it was computed from (`rows_digest`, `course.digest`) and the chart of
--   each variant of the switch "Fable" (`general`, `fable`), as `summary.course_charts` gives them. It is derived: the
--   job computes it again from the samples (`subscription_sample`, `operator_sample`) and replaces it.
-- - `subscription_course_ask`: per user and range the newest ask of a read whose stored course was missing or not
--   current, with the keys of the sealed names that read sent (`names`, `<record>: <key>`, as `summary.checked` takes
--   them: the hub matches a token file to the record of its name by them, ADR-091 section 3e) and when the job handled
--   it (`handled_at`); the job computes the asks whose `handled_at` is missing or older than `asked_at`, and a handled
--   ask keeps no key (`names` is empty again): the keys stay only while the job needs them. An ask whose computation
--   failed counts its failures since its last course (`failures`, `failed_at`) and waits before the next try, longer
--   with each failure; the asks that did not fail come first.
--
-- Neither table keeps a copy of what it overwrites: the course is derived again from the samples, and an ask is passing
-- (both `EXEMPT` in `agent_hub.storage.history`). Every change is additive: the previous hub code starts on this schema
-- and never reads the new tables.

CREATE TABLE hub.subscription_course (
  user_id     uuid        NOT NULL,
  range_id    text        NOT NULL CHECK (range_id IN ('1h', '5h', '24h', '7d', '30d', '90d')),
  since       timestamptz NOT NULL,
  until       timestamptz NOT NULL,
  step        integer     NOT NULL CHECK (step >= 300),
  computed_at timestamptz NOT NULL,
  rows_digest text        NOT NULL CHECK (rows_digest ~ '^[0-9a-f]{{64}}$'),
  general     jsonb       NOT NULL CHECK (jsonb_typeof(general) = 'object'),
  fable       jsonb       NOT NULL CHECK (jsonb_typeof(fable) = 'object'),
  PRIMARY KEY (user_id, range_id),
  CHECK (since < until)
);

CREATE TABLE hub.subscription_course_ask (
  user_id    uuid        NOT NULL,
  range_id   text        NOT NULL CHECK (range_id IN ('1h', '5h', '24h', '7d', '30d', '90d')),
  names      jsonb       NOT NULL CHECK (jsonb_typeof(names) = 'object'),
  asked_at   timestamptz NOT NULL,
  handled_at timestamptz,
  failed_at  timestamptz,
  failures   integer     NOT NULL DEFAULT 0 CHECK (failures >= 0),
  PRIMARY KEY (user_id, range_id)
);
-- the asks the job has not handled since they were made (`course.DUE`): the ones that did not fail first, oldest first
CREATE INDEX subscription_course_ask_due ON hub.subscription_course_ask (failures, asked_at)
  WHERE handled_at IS NULL OR handled_at < asked_at;

REVOKE ALL ON hub.subscription_course FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE, DELETE ON hub.subscription_course TO {writer};
REVOKE ALL ON hub.subscription_course_ask FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE, DELETE ON hub.subscription_course_ask TO {writer};
