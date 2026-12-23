-- 20261222203238_github_hook_delivered: the deliveries and the newest delivery of each GitHub hook, kept by the feed's write
-- requires: 0100_github_webhooks
--
-- `github_hook_delivered`: per GitHub hook the number of its rows in the feed `hub.github_delivery` and the newest
-- `received_at` of them, the two figures the operator's list of hooks shows (`GET /v1/platform/github-hooks`,
-- `agent_hub.webhooks.store.LISTED_HOOKS`). That list counted every feed row of each hook at every request, so it grew
-- with the feed, which is never deleted (E-66): 126 to 152 ms at 975,000 feed rows on develop 17d7b1eb, the violation
-- V67 of `docs/platform/hub-call-inventory.md`. Now the feed's one write (`store.record`) moves the row of its hook in
-- the same statement (`store.RECORD`, an insert with a data-modifying `WITH`), and the list reads it by the hook's key.
-- An update only adds to `deliveries` and only raises `last_received_at`; no row is deleted (E-66).
--
-- Fill: the existing feed rows are summed here once, in steps of `step` rows of `seq` (one statement each, bounded by
-- the step, not by the feed), inside the transaction of `agent-hub migrate`, which runs while the hub is stopped
-- (runbooks/platform-release.md steps 4 and 5), so no feed row is written meanwhile and the table starts equal to the
-- feed's counts. Measured on a work VM with 1 core and PostgreSQL 16 at 975,000 feed rows over 450 hooks
-- (`tests/platform/hub/monitoring/test_github_hooks_list_timing.py`, which reads the step from here), three runs per
-- size on 45c45b52, the slowest step per run: 100,000 rows 101.5, 99.8 and 114.5 ms; 50,000 rows 93.5, 75.0 and
-- 16.8 ms; 25,000 rows 16.4, 15.8 and 15.4 ms. The step is 25,000, the largest size whose slowest step stayed under
-- about 50 ms in every run. Those runs timed the fill right after the seed; two later runs at 25,000 had one step of
-- 66.2 and 103.5 ms each (the others 5 to 16 ms), the server still working off the seed, so the test now quiets the
-- database before the fill as before its timed calls (`tests/platform/hub/quiet.py`): then the slowest step of three
-- runs 10.5, 17.6 and 12.0 ms. See `docs/platform/hub-call-inventory/V67.md`.

CREATE TABLE hub.github_hook_delivered (
  hook_id          uuid        PRIMARY KEY,
  deliveries       bigint      NOT NULL CHECK (deliveries > 0),
  last_received_at timestamptz NOT NULL
);

DO $do$
DECLARE
  step constant bigint := 25000;
  top bigint;
  low bigint := 0;
BEGIN
  SELECT COALESCE(max(seq), 0) INTO top FROM hub.github_delivery;
  WHILE low < top LOOP
    INSERT INTO hub.github_hook_delivered AS k (hook_id, deliveries, last_received_at)
      SELECT hook_id, count(*), max(received_at) FROM hub.github_delivery
      WHERE seq > low AND seq <= low + step GROUP BY hook_id
      ON CONFLICT (hook_id) DO UPDATE SET deliveries = k.deliveries + EXCLUDED.deliveries,
        last_received_at = GREATEST(k.last_received_at, EXCLUDED.last_received_at);
    low := low + step;
  END LOOP;
END
$do$;

REVOKE ALL ON hub.github_hook_delivered FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.github_hook_delivered TO {writer};
