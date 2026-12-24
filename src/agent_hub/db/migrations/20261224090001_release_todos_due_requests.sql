-- 20261224090001_release_todos_due_requests: the counter of the requests of a repository's release count, so the queue loses no request (docs/platform/pull-request-records.md, "Releases")
-- requires: 20261224090000_release_todos_due
--
-- The job `records.contained` marked a row of `hub.release_todos_due` counted only while its `requested_at` was still
-- the one it read. A second request with the same time during a count (the same clock of two writers, or a coarse
-- clock) left `requested_at` as it was, so the mark took it for the request the count had read: that request was lost
-- until the next one. `requests` counts the requests instead: every upsert of the queue raises it by one on conflict
-- (a new row starts at 0), the job reads it with the open rows, and the mark sets `counted_at` only while `requests` is
-- still the one it read. `requested_at` stays the order of the open rows (`release_todos_due_open`).
--
-- Default 0 and no backfill: an existing row keeps its open or counted state, and its next request raises the counter.
-- While the switch `task_todos` is off, nothing writes or reads this table.

ALTER TABLE hub.release_todos_due ADD COLUMN requests bigint NOT NULL DEFAULT 0;
