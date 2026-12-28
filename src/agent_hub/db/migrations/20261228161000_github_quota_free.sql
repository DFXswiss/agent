-- 20261228161000_github_quota_free: the free share of the GitHub quota over all identities, kept beside the scarcest one (ADR-1914)
-- requires: 20261227150750_github_quota_shares
--
-- For the headline figure of `GET /v1/platform/github-quota` (`agent_hub.github_budgets.quota`, field `free`). It is a
-- figure of all identities, whose number has no bound, so the job `github_budgets.quota` keeps it in the pass that
-- finds the scarcest one and no request computes it (E-87):
--
-- - `rate_limit` and `remaining`: the limits and what is left of them, added up over every identity with a live word;
-- - `free_percent`: that share as the page shows it, with one decimal, 0 only when nothing is left (E-101);
-- - `live`: how many identities have a live word, and `usable` how many of them a read may use now.
--
-- All five NULL: no identity has a live word, or no pass has written them yet. `written_at` is now the time of the last
-- pass, which writes the row every time, so a reader knows a figure that is no longer kept.
--
-- Additive, without a back-fill: the next pass, ten seconds later at most, fills them. The previous hub code names its
-- columns and runs on this schema; it leaves the five as they are, so no CHECK ties them to `identity`.

ALTER TABLE hub.github_quota_scarcest
  ADD COLUMN rate_limit   bigint           NULL CHECK (rate_limit > 0),
  ADD COLUMN remaining    bigint           NULL CHECK (remaining >= 0),
  ADD COLUMN free_percent double precision NULL CHECK (free_percent >= 0 AND free_percent <= 100),
  ADD COLUMN usable       integer          NULL CHECK (usable >= 0),
  ADD COLUMN live         integer          NULL CHECK (live > 0),
  ADD CONSTRAINT github_quota_scarcest_free
    CHECK (num_nulls(rate_limit, remaining, free_percent, usable, live) IN (0, 5)),
  ADD CONSTRAINT github_quota_scarcest_parts CHECK (remaining <= rate_limit AND usable <= live);
