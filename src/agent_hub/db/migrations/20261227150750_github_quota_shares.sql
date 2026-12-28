-- 20261227150750_github_quota_shares: the lowest share of a GitHub quota left per hour and minute, the hub's own newest word and the kept figures of all identities (ADR-1914)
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
-- that ended, so a minute after the reset read as used up. `limit_live` NULL: a row from before this migration, also
-- after a later word reached it; its limit and remaining then count beside `share_min` (`quota.MINUTES`).
--
-- `hub.github_hub_word` is the newest word of GitHub to the hub's own clients per identity and resource, replaced as
-- GitHub's word moves (`store.HUB_WORD_UPSERT`). It is no word of an executor: the view that steers their requests
-- (`hub.github_budget_word`) never reads it.
--
-- The number of identities has no bound, so what the chart says about all of them is kept and not computed per request
-- (E-87):
--
-- - `hub.github_held_total` is the number of requests held back for all identities of a resource per UTC hour
--   (`seconds` 3600) and, of the executors' alone, per minute (60). The trigger `github_budget_hour_kept` adds what a
--   statement changes in the holds of `hub.github_budget_hour`; the fold adds a report's to its minute in the same
--   transaction (`store.HELD_UPSERT`). Only the fold and the hub's meter write hours, both outside a request.
-- - `hub.github_quota_identity` is each identity's newest hour with a live word or a held request, by the same trigger.
-- - `hub.github_quota_scarcest` is the identity with the smallest current share left, replaced by the job
--   `github_budgets.quota` every ten seconds; `identity` and `reset_at` NULL: none has a live word.
--
-- Back-fill: the totals of every stored hour and of the minutes the longest window by the minute still reads (a day
-- and the hour before it), less the reports whose fold is still to come and adds them, and the newest hour of every
-- identity. The hub is stopped while it migrates (runbooks/platform-release.md steps 4 and 5), so no request waits.
-- The words of the past are gone, so no share is filled in. Additive: the previous hub code names its columns and
-- runs on this schema; the trigger counts its hours too, whose holds then count with the hour and not with their
-- minute.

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

CREATE TABLE hub.github_held_total (
  resource  text        NOT NULL CHECK (resource ~ '^[a-z_]{{1,32}}$'),
  seconds   smallint    NOT NULL CHECK (seconds IN (60, 3600)),
  start     timestamptz NOT NULL CHECK (extract(epoch FROM start) % seconds = 0),
  held      bigint      NOT NULL,
  PRIMARY KEY (resource, seconds, start)
);
REVOKE ALL ON hub.github_held_total FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.github_held_total TO {writer};

CREATE TABLE hub.github_quota_identity (
  resource   text        NOT NULL CHECK (resource ~ '^[a-z_]{{1,32}}$'),
  identity   text        NOT NULL CHECK (identity ~ '^((account|installation|app):[0-9]{{1,20}}|key:[0-9a-f]{{32}})$'),
  last_hour  timestamptz NOT NULL CHECK (extract(epoch FROM last_hour) % 3600 = 0),
  PRIMARY KEY (resource, identity)
);
REVOKE ALL ON hub.github_quota_identity FROM PUBLIC;
GRANT SELECT ON hub.github_quota_identity TO {writer};

CREATE TABLE hub.github_quota_scarcest (
  resource    text        NOT NULL PRIMARY KEY CHECK (resource ~ '^[a-z_]{{1,32}}$'),
  identity    text        NULL CHECK (identity ~ '^((account|installation|app):[0-9]{{1,20}}|key:[0-9a-f]{{32}})$'),
  reset_at    timestamptz NULL,
  written_at  timestamptz NOT NULL,
  CHECK ((identity IS NULL) = (reset_at IS NULL))
);
REVOKE ALL ON hub.github_quota_scarcest FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.github_quota_scarcest TO {writer};

INSERT INTO hub.github_held_total (resource, seconds, start, held)
  SELECT resource, 3600, hour, sum(held_write + held_read + held_background)
  FROM hub.github_budget_hour GROUP BY 1, 3 HAVING sum(held_write + held_read + held_background) > 0;
INSERT INTO hub.github_held_total (resource, seconds, start, held)
  SELECT resource, 60, minute, sum(held) FROM (
    SELECT resource, minute, held_write + held_read + held_background AS held
      FROM hub.github_budget_count WHERE minute >= date_trunc('hour', now(), 'UTC') - interval '25 hours'
    UNION ALL
    SELECT b ->> 1, date_trunc('minute', r.received_at),
        -((b -> 6 ->> 3)::bigint + (b -> 6 ->> 4)::bigint + (b -> 6 ->> 5)::bigint)
      FROM hub.github_budget_report r CROSS JOIN LATERAL jsonb_array_elements(r.budgets) b
      WHERE r.received_at >= date_trunc('hour', now(), 'UTC') - interval '25 hours') m
  GROUP BY 1, 3 HAVING sum(held) > 0;
INSERT INTO hub.github_quota_identity (resource, identity, last_hour)
  SELECT resource, identity, max(hour) FROM hub.github_budget_hour
  WHERE limit_live OR held_write + held_read + held_background > 0 GROUP BY 1, 2;

-- One statement trigger per kind of change. An upsert that inserts and updates hours fires both, and each writes the
-- shared rows in the order of its own keys, so together they have no common order. The advisory lock gives one: the
-- first trigger of a pass takes it before any shared row and the pass holds it to its end, so of the fold and the hub's
-- meter one writes them after the other. Whoever holds it has written its hours already and waits for no row of the
-- other.
CREATE FUNCTION hub.github_quota_kept() RETURNS trigger
  LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
BEGIN
  PERFORM pg_advisory_xact_lock(hashtextextended('hub.github_quota_kept', 0));
  INSERT INTO hub.github_quota_identity AS k (resource, identity, last_hour)
    SELECT n.resource, n.identity, max(n.hour) FROM after_rows n
    WHERE n.limit_live OR n.held_write + n.held_read + n.held_background > 0 GROUP BY 1, 2 ORDER BY 1, 2
    ON CONFLICT (resource, identity) DO UPDATE SET last_hour = EXCLUDED.last_hour
      WHERE EXCLUDED.last_hour > k.last_hour;
  IF TG_OP = 'INSERT' THEN
    INSERT INTO hub.github_held_total AS t (resource, seconds, start, held)
      SELECT n.resource, 3600, n.hour, sum(n.held_write + n.held_read + n.held_background)
      FROM after_rows n GROUP BY 1, 3 HAVING sum(n.held_write + n.held_read + n.held_background) <> 0 ORDER BY 1, 3
      ON CONFLICT (resource, seconds, start) DO UPDATE SET held = t.held + EXCLUDED.held;
  ELSE
    INSERT INTO hub.github_held_total AS t (resource, seconds, start, held)
      SELECT x.resource, 3600, x.hour, sum(x.held)
      FROM (SELECT n.resource, n.hour, n.held_write + n.held_read + n.held_background AS held FROM after_rows n
        UNION ALL SELECT o.resource, o.hour, -(o.held_write + o.held_read + o.held_background) FROM before_rows o) x
      GROUP BY 1, 3 HAVING sum(x.held) <> 0 ORDER BY 1, 3
      ON CONFLICT (resource, seconds, start) DO UPDATE SET held = t.held + EXCLUDED.held;
  END IF;
  RETURN NULL;
END
$$;
REVOKE ALL ON FUNCTION hub.github_quota_kept() FROM PUBLIC;
CREATE TRIGGER github_budget_hour_kept AFTER INSERT ON hub.github_budget_hour
  REFERENCING NEW TABLE AS after_rows FOR EACH STATEMENT EXECUTE FUNCTION hub.github_quota_kept();
CREATE TRIGGER github_budget_hour_kept_change AFTER UPDATE ON hub.github_budget_hour
  REFERENCING OLD TABLE AS before_rows NEW TABLE AS after_rows FOR EACH STATEMENT
  EXECUTE FUNCTION hub.github_quota_kept();
ALTER TABLE hub.github_budget_hour ENABLE ALWAYS TRIGGER github_budget_hour_kept;
ALTER TABLE hub.github_budget_hour ENABLE ALWAYS TRIGGER github_budget_hour_kept_change;
