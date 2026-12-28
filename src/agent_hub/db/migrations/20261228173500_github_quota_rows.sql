-- 20261228173500_github_quota_rows: each GitHub identity's current share, name and place in the order, kept for the requests (ADR-1914)
-- requires: 20261228161000_github_quota_free
--
-- For the rows of `GET /v1/platform/github-quota` and `GET /v1/platform/github-quota/identities`
-- (`agent_hub.github_budgets.quota`). The number of identities has no bound, so their order by what is left is kept and
-- read by an index instead of being computed in a request or in the browser (E-87, E-101).
--
-- `hub.github_quota_row` is one row per identity of `hub.github_quota_identity`, written by the job
-- `github_budgets.quota` where it changed:
--
-- - `last_hour`: as in `hub.github_quota_identity`, at the pass;
-- - `app`, `account`: the names the hub knows it by (`quota.names`); `place` is its place by name: the kind, the
--   account, the App and the identity, compared byte by byte;
-- - `rate_limit`, `remaining`, `free_percent`, `reset_at`: its live window, all four NULL while it has none;
-- - `scarcity`: the share left before its rounding, 0 to 1, and 2 without a live window, so ascending it is the scarcest
--   first and those without a live window last; the identity breaks a tie.
--
-- A table of its own: the trigger `github_budget_hour_kept` writes `hub.github_quota_identity` within the fold, and no
-- pass of the job holds up a fold.
--
-- `hub.github_quota_scarcest.first_reset_at` is the earliest reset among the windows the free share adds up. From then
-- on that figure counts a window that ended, so a reader knows it is no longer the current one. NULL: no live window, or
-- a row of the hub before this migration.
--
-- Back-fill: every identity without a name and without a live window; the next pass, ten seconds later at most, fills
-- them in. Additive: the previous hub code reads and writes none of this and leaves `first_reset_at` as it is.

CREATE TABLE hub.github_quota_row (
  resource      text             NOT NULL CHECK (resource ~ '^[a-z_]{{1,32}}$'),
  identity      text COLLATE "C" NOT NULL
    CHECK (identity ~ '^((account|installation|app):[0-9]{{1,20}}|key:[0-9a-f]{{32}})$'),
  last_hour     timestamptz      NOT NULL,
  app           text             NULL,
  account       text             NULL,
  place         text COLLATE "C" NOT NULL,
  rate_limit    integer          NULL CHECK (rate_limit > 0),
  remaining     integer          NULL CHECK (remaining >= 0),
  free_percent  double precision NULL CHECK (free_percent >= 0 AND free_percent <= 100),
  reset_at      timestamptz      NULL,
  scarcity      double precision NOT NULL CHECK (scarcity >= 0 AND (scarcity <= 1 OR scarcity = 2)),
  PRIMARY KEY (resource, identity),
  CONSTRAINT github_quota_row_window CHECK (num_nulls(rate_limit, remaining, free_percent, reset_at) IN (0, 4)),
  CONSTRAINT github_quota_row_order CHECK ((reset_at IS NULL) = (scarcity = 2))
);
CREATE INDEX github_quota_row_scarcity ON hub.github_quota_row (resource, scarcity, identity);
CREATE INDEX github_quota_row_place ON hub.github_quota_row (resource, place);
REVOKE ALL ON hub.github_quota_row FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.github_quota_row TO {writer};

INSERT INTO hub.github_quota_row (resource, identity, last_hour, place, scarcity)
  SELECT resource, identity, last_hour,
    CASE split_part(identity, ':', 1) WHEN 'installation' THEN '0' WHEN 'app' THEN '1' WHEN 'account' THEN '2' ELSE '3' END
      || ' ~ ~ ' || identity, 2
  FROM hub.github_quota_identity;

ALTER TABLE hub.github_quota_scarcest ADD COLUMN first_reset_at timestamptz NULL;
