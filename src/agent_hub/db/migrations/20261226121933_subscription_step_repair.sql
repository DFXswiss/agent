-- 20261226121933_subscription_step_repair: the rows a backfill kept of a token file's replaced read sample, again
-- requires: 20261224221700_subscription_newest
--
-- A sample never read may replace a read one of its bucket. The backfill (`subscriptions.fill_steps`) could read a
-- token file's read sample, wait while the replacement took back that sample's rows, and then write them: a row of a read
-- sample beats every later one never read, so it stayed (Review 2 of #2721). The backfill checks that now
-- (`agent_hub.subscriptions.steps`); this file repairs what it may have left before.
--
-- A row is wrong when the bucket of its read sample holds another sample. A bucket without a sample proves nothing: its
-- sample may have reached the end of its retention. The wrong rows go, and only when there was one the backfill
-- does the token files again from the stored samples (its rows win only where they are newer); the records stay done. Until
-- then the course says it is not complete (`history_page.prepared`). Each row costs one probe of the primary key of
-- `operator_sample`. The hub is stopped while a migration runs, so no backfill writes meanwhile. No sample is changed.

WITH steps AS (
  DELETE FROM hub.operator_step s USING hub.operator_sample p
  WHERE s.read AND p.device_id = s.device_id AND p.label = s.label
    AND p.bucket = pg_catalog.date_bin('5 minutes', s.at, '1970-01-01 00:00:00+00')
    AND (p.at <> s.at OR (p.entry->>'fetched_at') IS NULL)
  RETURNING 1
), newest AS (
  DELETE FROM hub.operator_newest n USING hub.operator_sample p
  WHERE n.read AND p.device_id = n.device_id AND p.label = n.label
    AND p.bucket = pg_catalog.date_bin('5 minutes', n.at, '1970-01-01 00:00:00+00')
    AND (p.at <> n.at OR (p.entry->>'fetched_at') IS NULL)
  RETURNING 1
)
UPDATE hub.subscription_step_fill
SET done = false, device_id = NULL, label = NULL, file_bucket = NULL, file_read = NULL,
    newest_done = false, newest_device = NULL, newest_label = NULL
WHERE id = 1 AND (EXISTS (SELECT 1 FROM steps) OR EXISTS (SELECT 1 FROM newest));
