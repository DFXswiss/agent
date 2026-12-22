-- 20261222130258_subscription_course: Each user's course of net free for the four steps of the web, prepared by a job and read by the summary
-- requires: 0062_subscription_history
--
-- ADR-1191 section 4 (a result prepared in the background and stored, which the call only reads): at 200 subscriptions
-- over 90 days the course of `GET /v1/me/subscriptions/summary` took 2.5 to 3.5 s per request on one core, its read of
-- the 72,200 samples alone about 1 s. The job `subscriptions.prepare_courses` (`agent_hub.subscriptions.prepared`)
-- now computes each user's course for the four steps of the web (300 s for 1, 5 and 24 hours, 1800 s for 7 days, 7200 s
-- for 30 days, 21600 s for 90 days; each over the longest range of its step and its lead step, on the grid that ends
-- with the step holding the job's now) and stores it here; the request reads one row and answers the steps it asks for,
-- with the time of the preparation (`prepared_at`).
--
-- One row per user and step, replaced by the next pass: a figure derived from the samples, which stay in
-- `hub.subscription_sample` (rule E-66: `agent_hub.storage.history.EXEMPT`, class 3c, as `task_attention`). `charts`
-- holds the course of both variants of the switch "Fable" as `agent_hub.subscriptions.summary.course_charts` answers
-- it (`general` and `fable`). No foreign key: the user's ID only, as the other derived tables.

CREATE TABLE hub.subscription_course (
  user_id      uuid        NOT NULL,
  step         integer     NOT NULL CHECK (step IN (300, 1800, 7200, 21600)),
  since        timestamptz NOT NULL,
  until        timestamptz NOT NULL CHECK (until > since),
  prepared_at  timestamptz NOT NULL,
  charts       jsonb       NOT NULL CHECK (jsonb_typeof(charts) = 'object'),
  PRIMARY KEY (user_id, step)
);

REVOKE ALL ON hub.subscription_course FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.subscription_course TO {writer};
