-- 20261228173500_github_quota_rows: each GitHub identity's current share and name, the kept generations of their order and the state of the kept figures (ADR-1914)
-- requires: 20261228161000_github_quota_free
--
-- For the rows of `GET /v1/platform/github-quota` and `GET /v1/platform/github-quota/identities`
-- (`agent_hub.github_budgets.quota`). The number of identities has no bound, so their figures, their order and whether
-- they are the current ones are kept, and a request reads them by an index instead of computing them (E-87, E-101).
-- The job `github_budgets.quota` alone writes all four tables, a pass in one transaction.
--
-- - `hub.github_quota_row` is one row per identity, written where it changed: `app` and `account` are the names the hub
--   knows it by (`quota.names`); `rate_limit`, `remaining`, `free_percent` and `reset_at` its live window, all four
--   NULL while it has none.
-- - `hub.github_quota_order` is one row per generation of the order: which identities each period of the chart shows and
--   in what order. `digest` is the SHA-256 of all of it, so a pass writes a new generation only when it changed;
--   `kept_at` is the first and `confirmed_at` the last pass that found it, so an answer has a window it is the order of;
--   `replaced_at` is when the next one took its place, and NULL for the newest. The pages of one read all name one
--   generation, so none is lost or doubled between them; a replaced one is kept for `quota.GENERATION_KEPT`.
-- - `hub.github_quota_page` is that order in slices of `quota.SLICE` identities, per period (`range_id`) and order
--   (`sort`), `page` from 0.
-- - `hub.github_quota_phase` is what the kept figures are from the pass on, each `state` until its `ends_at`: `current`
--   until the first window they count ends, then `renewing`, and `behind` once a pass is overdue; `none` in place of the
--   first two while no identity has a live window. The state of a moment is the one that ends first after it.
--
-- Starts empty: the first pass, seconds after the hub starts, writes all of it, and until then the answer has no rows
-- and says that the figures are behind. Additive: the previous hub code reads and writes none of these tables.

CREATE TABLE hub.github_quota_row (
  resource      text             NOT NULL CHECK (resource ~ '^[a-z_]{{1,32}}$'),
  identity      text             NOT NULL
    CHECK (identity ~ '^((account|installation|app):[0-9]{{1,20}}|key:[0-9a-f]{{32}})$'),
  app           text             NULL,
  account       text             NULL,
  rate_limit    integer          NULL CHECK (rate_limit > 0),
  remaining     integer          NULL CHECK (remaining >= 0),
  free_percent  double precision NULL CHECK (free_percent >= 0 AND free_percent <= 100),
  reset_at      timestamptz      NULL,
  PRIMARY KEY (resource, identity),
  CONSTRAINT github_quota_row_window CHECK (num_nulls(rate_limit, remaining, free_percent, reset_at) IN (0, 4))
);
REVOKE ALL ON hub.github_quota_row FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.github_quota_row TO {writer};

CREATE TABLE hub.github_quota_order (
  resource     text        NOT NULL CHECK (resource ~ '^[a-z_]{{1,32}}$'),
  generation   bigint      NOT NULL CHECK (generation > 0),
  digest       bytea       NOT NULL CHECK (octet_length(digest) = 32),
  kept_at      timestamptz NOT NULL,
  confirmed_at timestamptz NOT NULL,
  replaced_at  timestamptz NULL,
  PRIMARY KEY (resource, generation)
);
REVOKE ALL ON hub.github_quota_order FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE, DELETE ON hub.github_quota_order TO {writer};

CREATE TABLE hub.github_quota_page (
  resource    text    NOT NULL CHECK (resource ~ '^[a-z_]{{1,32}}$'),
  generation  bigint  NOT NULL,
  range_id    text    NOT NULL CHECK (range_id IN ('1h', '5h', '24h', '7d', '30d', '90d')),
  sort        text    NOT NULL CHECK (sort IN ('scarcest', 'name')),
  page        integer NOT NULL CHECK (page >= 0),
  identities  text[]  NOT NULL CHECK (cardinality(identities) > 0),
  PRIMARY KEY (resource, generation, range_id, sort, page)
);
REVOKE ALL ON hub.github_quota_page FROM PUBLIC;
GRANT SELECT, INSERT, DELETE ON hub.github_quota_page TO {writer};

CREATE TABLE hub.github_quota_phase (
  resource  text        NOT NULL CHECK (resource ~ '^[a-z_]{{1,32}}$'),
  state     text        NOT NULL CHECK (state IN ('current', 'none', 'renewing', 'behind')),
  ends_at   timestamptz NULL,
  PRIMARY KEY (resource, state),
  CONSTRAINT github_quota_phase_end CHECK ((ends_at IS NULL) = (state = 'behind'))
);
REVOKE ALL ON hub.github_quota_phase FROM PUBLIC;
GRANT SELECT, INSERT, DELETE ON hub.github_quota_phase TO {writer};
