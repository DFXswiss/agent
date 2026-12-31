-- 20261230190000_subscription_overview: the figures of a person's subscriptions a small view shows, kept by a job so that no request and no client computes them
-- requires: 20261215092422_urgency_figure
-- requires: 20261226115432_usage_day
--
-- KONZEPT E-101 wants what a page shows kept in the hub's database before a page asks for it (ADR-4570). One row per
-- person holds the next releases over all providers, how many subscriptions stand in each tenth of the scale of net
-- free, the urgencies paused now with the share that decides and the time "low" runs again, and the tokens of the day
-- with the average of the seven days before. The job `subscriptions.overview` (`agent_hub.subscriptions.overview`) alone
-- writes it, for every active human member of an organization; `GET /v1/me/subscriptions/summary` reads it.
--
-- `org_ids` are the organizations the person was a member of when the row was made: a reader gets the row only while
-- they are the same, so nobody reads figures of an organization after leaving it.
--
-- The hub does not delete (E-66): the writer inserts a row and overwrites it with a newer computation. People and
-- organizations are plain IDs without a foreign key. The table is derived, so no export carries it and the job's first
-- passes fill it. Additive: the previous hub code starts on this schema and never reads the new table.

CREATE TABLE hub.subscription_overview (
  user_id             uuid             PRIMARY KEY,
  org_ids             uuid[]           NOT NULL,
  releases            jsonb            NULL CHECK (jsonb_typeof(releases) = 'array'),
  tenths              integer[]        NOT NULL CHECK (cardinality(tenths) = 10),
  paused              text[]           NOT NULL CHECK (paused <@ ARRAY['low', 'normal', 'high']),
  lowest_free_percent double precision NULL CHECK (lowest_free_percent >= 0 AND lowest_free_percent <= 100),
  low_runs_again_at   timestamptz      NULL,
  zone                text             NOT NULL,
  day                 date             NOT NULL,
  tokens              jsonb            NOT NULL CHECK (jsonb_typeof(tokens) = 'array'),
  tokens_prepared     boolean          NOT NULL,
  computed_at         timestamptz      NOT NULL
);

REVOKE ALL ON hub.subscription_overview FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.subscription_overview TO {writer};
