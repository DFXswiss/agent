-- 20261227150750_github_quota_shares: the lowest share of a GitHub quota left per hour and minute, and the hub's own newest word (ADR-1914)
-- requires: 20261221151506_github_capacity
--
-- For `GET /v1/platform/github-quota` (`agent_hub.github_budgets.quota`), whose kept figures left out these facts:
--
-- `hub.github_budget_hour.share_min` is the lowest share left (remaining by limit, 0 to 1) that any word named whose
-- window touches the hour (`store.HOUR_UPSERT`). The row keeps the limit and remaining of the one word with the highest
-- consumption; when GitHub raises the limit within the hour, that is a later word with requests left, and the hour no
-- longer says that the quota was used up: 0 of 5,000 left, then 900 of 6,000. NULL: a row from before this migration,
-- or one no such word reached. `hub_share_min` is the same of the words of the hub's own clients alone, whose window had
-- not ended when they came (`store.record_hub`): the hub writes no minutes, so nothing else tells an hour it saw used up
-- from one an idle executor's word of an ended window touches. NULL: no such word, or a row from before.
--
-- `hub.github_budget_count` gains `share_min`, the same per minute, of the words whose window had not ended when they
-- came, and `limit_live`, whether there was one (`store.MINUTE_UPSERT`). An idle executor repeats the word of a window
-- that ended, so a minute after the reset read as used up. `limit_live` NULL: a row from before this migration.
--
-- `hub.github_hub_word` is the newest word of GitHub to the hub's own clients per identity and resource, replaced as
-- GitHub's word moves (`store.HUB_WORD_UPSERT`). It is no word of an executor: the view that steers their requests
-- (`hub.github_budget_word`) never reads it.
--
-- No row is filled in, since the words of the past are gone. Additive: the previous hub code names its columns and runs
-- on this schema.

ALTER TABLE hub.github_budget_hour
  ADD COLUMN share_min     double precision NULL CHECK (share_min >= 0 AND share_min <= 1),
  ADD COLUMN hub_share_min double precision NULL CHECK (hub_share_min >= 0 AND hub_share_min <= 1);
ALTER TABLE hub.github_budget_count
  ADD COLUMN share_min  double precision NULL CHECK (share_min >= 0 AND share_min <= 1),
  ADD COLUMN limit_live boolean NULL;

CREATE TABLE hub.github_hub_word (
  identity    text        NOT NULL CHECK (identity ~ '^((account|installation|app):[0-9]{{1,20}}|key:[0-9a-f]{{32}})$'),
  resource    text        NOT NULL CHECK (resource ~ '^[a-z_]{{1,32}}$'),
  rate_limit  integer     NOT NULL CHECK (rate_limit > 0),
  remaining   integer     NOT NULL CHECK (remaining >= 0),
  reset_at    timestamptz NOT NULL,
  written_at  timestamptz NOT NULL,
  PRIMARY KEY (identity, resource)
);
REVOKE ALL ON hub.github_hub_word FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.github_hub_word TO {writer};
