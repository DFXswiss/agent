-- 20261221141500_github_capacity: the GitHub consumption per credential and hour, and the count of every GitHub quota wait (ADR-1914)
-- requires: 20261212160512_github_budgets
--
-- The owner's rule of 2026-12-21: no task may ever be slowed by a GitHub quota; every wait for one is a defect. The
-- hub measures what each credential consumes per hour against the real limit GitHub names
-- (`GET /v1/platform/github-capacity`, `agent_hub.github_budgets.capacity`) and counts every wait as a defect
-- (`agent_hub.github_budgets.defects`, the audit action `github.quota_wait`, the textfile counter
-- `agent_hub_github_quota_waits_total`).
--
-- `hub.github_budget_hour` adds the executors' reports up per identity, resource and hour exactly as
-- `hub.github_budget_count` does per minute (an update only adds counts and holds, takes the longer hold, the lower
-- remaining and the higher limit), so the capacity view reads at most one row per budget and hour instead of sixty.
-- It is filled from the minute rows kept since 2026-12-12 once, here; from then on each report writes both.
--
-- `hub.github_quota_wait` counts the waits per identity, resource and lane: the requests a report names as held per
-- lane (`write`, `read`, `background`), and the waits a runner reports for the operations of a session
-- (`session_wait` with `cause: github_quota`, lane `operation`, identity and resource `any`: that report names no
-- credential). An update only adds. No row of either table is deleted (E-66).

CREATE TABLE hub.github_budget_hour (
  identity            text        NOT NULL CHECK (identity ~ '^((account|installation|app):[0-9]{{1,20}}|key:[0-9a-f]{{32}})$'),
  resource            text        NOT NULL CHECK (resource ~ '^[a-z_]{{1,32}}$'),
  hour                timestamptz NOT NULL CHECK (date_trunc('hour', hour) = hour),
  rate_limit          integer     NOT NULL CHECK (rate_limit > 0),
  remaining_min       integer     NOT NULL CHECK (remaining_min >= 0),
  counted_write       bigint      NOT NULL DEFAULT 0 CHECK (counted_write >= 0),
  counted_read        bigint      NOT NULL DEFAULT 0 CHECK (counted_read >= 0),
  counted_background  bigint      NOT NULL DEFAULT 0 CHECK (counted_background >= 0),
  held_write          bigint      NOT NULL DEFAULT 0 CHECK (held_write >= 0),
  held_read           bigint      NOT NULL DEFAULT 0 CHECK (held_read >= 0),
  held_background     bigint      NOT NULL DEFAULT 0 CHECK (held_background >= 0),
  longest_write       integer     NOT NULL DEFAULT 0 CHECK (longest_write >= 0),
  longest_read        integer     NOT NULL DEFAULT 0 CHECK (longest_read >= 0),
  longest_background  integer     NOT NULL DEFAULT 0 CHECK (longest_background >= 0),
  PRIMARY KEY (identity, resource, hour)
);
CREATE INDEX github_budget_hour_hour ON hub.github_budget_hour (hour);

INSERT INTO hub.github_budget_hour (identity, resource, hour, rate_limit, remaining_min, counted_write, counted_read,
  counted_background, held_write, held_read, held_background, longest_write, longest_read, longest_background)
SELECT identity, resource, date_trunc('hour', minute), max(rate_limit), min(remaining_min), sum(counted_write),
  sum(counted_read), sum(counted_background), sum(held_write), sum(held_read), sum(held_background),
  max(longest_write), max(longest_read), max(longest_background)
FROM hub.github_budget_count GROUP BY identity, resource, date_trunc('hour', minute);

CREATE TABLE hub.github_quota_wait (
  identity    text        NOT NULL CHECK (identity = 'any' OR identity ~ '^((account|installation|app):[0-9]{{1,20}}|key:[0-9a-f]{{32}})$'),
  resource    text        NOT NULL CHECK (resource ~ '^[a-z_]{{1,32}}$'),
  lane        text        NOT NULL CHECK (lane IN ('write', 'read', 'background', 'operation')),
  waits       bigint      NOT NULL CHECK (waits >= 0),
  longest_s   integer     NOT NULL CHECK (longest_s >= 0),
  first_at    timestamptz NOT NULL,
  last_at     timestamptz NOT NULL,
  PRIMARY KEY (identity, resource, lane)
);

-- `hub.github_limit_change` keeps every change of the limit GitHub names for an identity and resource
-- (`x-ratelimit-limit` of the resource): a report whose limit differs from the newest row adds one, so a change of
-- an installation's limit (GitHub raises it with the repositories and users of the organization) is visible over
-- time. It is filled once from the minute rows, one row for each minute whose limit differs from the minute before.
CREATE TABLE hub.github_limit_change (
  identity    text        NOT NULL CHECK (identity ~ '^((account|installation|app):[0-9]{{1,20}}|key:[0-9a-f]{{32}})$'),
  resource    text        NOT NULL CHECK (resource ~ '^[a-z_]{{1,32}}$'),
  at          timestamptz NOT NULL,
  rate_limit  integer     NOT NULL CHECK (rate_limit > 0),
  PRIMARY KEY (identity, resource, at)
);
CREATE INDEX github_limit_change_at ON hub.github_limit_change (at);

INSERT INTO hub.github_limit_change (identity, resource, at, rate_limit)
SELECT identity, resource, minute, rate_limit FROM (
  SELECT identity, resource, minute, rate_limit,
    lag(rate_limit) OVER (PARTITION BY identity, resource ORDER BY minute) AS before
  FROM hub.github_budget_count
) found WHERE before IS DISTINCT FROM rate_limit;

REVOKE ALL ON hub.github_limit_change FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.github_limit_change TO {writer};
REVOKE ALL ON hub.github_budget_hour FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.github_budget_hour TO {writer};
REVOKE ALL ON hub.github_quota_wait FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.github_quota_wait TO {writer};
