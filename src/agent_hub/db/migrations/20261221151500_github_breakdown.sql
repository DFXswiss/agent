-- 20261221151500_github_breakdown: the GitHub requests per credential and hour by caller, endpoint, outcome and task (ADR-1914 addendum)
-- requires: 20261221141500_github_capacity
--
-- The owner's addition of 2026-12-21: the capacity view also shows the consumption by endpoint, by caller and by task,
-- per hour and identity, and what the response cache already saved. The executors count every request of a budget by
-- type of work (an operation type, `keeper`, `outcomes`, `auto_merge`, `auto_merge_attempt`, `ci`, `other`), endpoint
-- (`agent_runner.github.quota.endpoint_of`, a fixed set without names) and outcome (`counted`: GitHub was asked;
-- `not_modified`, `cached`, `fresh`, `coalesced`, `batched`: answered without a request of the quota) and the counted
-- ones per session, and report them with their budgets (`POST /v1/device/github-budgets`, `calls`, `session_calls`).
--
-- `hub.github_call_hour` adds them up per identity, resource, hour, type, endpoint and outcome; `hub.github_task_hour`
-- adds the counted requests per identity, resource, hour and task (the hub maps each session to its task). Both are
-- kept per hour, not per minute: the capacity view reads hours, and a minute row per label would multiply the rows
-- sixtyfold without a reader (ADR-1914 addendum, "Granularity"). An update only adds; no row is deleted (E-66).

CREATE TABLE hub.github_call_hour (
  identity  text        NOT NULL CHECK (identity ~ '^((account|installation|app):[0-9]{{1,20}}|key:[0-9a-f]{{32}})$'),
  resource  text        NOT NULL CHECK (resource ~ '^[a-z_]{{1,32}}$'),
  hour      timestamptz NOT NULL CHECK (date_trunc('hour', hour) = hour),
  kind      text        NOT NULL CHECK (kind ~ '^[a-z][a-z0-9_.]{{0,63}}$'),
  endpoint  text        NOT NULL CHECK (endpoint ~ '^(GET|POST|PATCH|PUT|DELETE|HEAD) /[A-Za-z0-9_./{{}}*-]{{0,200}}$'),
  outcome   text        NOT NULL CHECK (outcome IN ('counted', 'not_modified', 'cached', 'fresh', 'coalesced', 'batched')),
  calls     bigint      NOT NULL CHECK (calls >= 0),
  PRIMARY KEY (identity, resource, hour, kind, endpoint, outcome)
);
CREATE INDEX github_call_hour_hour ON hub.github_call_hour (hour);

CREATE TABLE hub.github_task_hour (
  identity  text        NOT NULL CHECK (identity ~ '^((account|installation|app):[0-9]{{1,20}}|key:[0-9a-f]{{32}})$'),
  resource  text        NOT NULL CHECK (resource ~ '^[a-z_]{{1,32}}$'),
  hour      timestamptz NOT NULL CHECK (date_trunc('hour', hour) = hour),
  task_id   uuid        NOT NULL,
  calls     bigint      NOT NULL CHECK (calls >= 0),
  PRIMARY KEY (identity, resource, hour, task_id)
);
CREATE INDEX github_task_hour_hour ON hub.github_task_hour (hour);

REVOKE ALL ON hub.github_call_hour FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.github_call_hour TO {writer};
REVOKE ALL ON hub.github_task_hour FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.github_task_hour TO {writer};
