-- 20261229131500_merge_request_answered: the time the writer's answer to a request's last write came, for a refusal that may hide a merge (ADR-1660 section 4)
-- requires: 20261219035921_merge_request_enqueued
--
-- A refusal that may hide a merge waits `queued` with `merge_unconfirmed` or `merge_unconfirmed_workflows`, and the
-- executor decides it by the hub's own facts of the pull request alone (`agent_hub.merging.executor._confirmed`). Those
-- facts say "not merged" only when the hub read them after GitHub answered: a row read before the answer (a lost
-- webhook, a stalled reader, a pull request outside the core repositories read every 60 to 1800 seconds) may show the
-- pull request open although the write merged it. `answered_at` keeps the hub's time of that answer, set once when the
-- request starts to wait; neither a claim, a look nor a cancel moves it, as they move `updated_at` and `looked_at`. The
-- refusal is recorded only on a read of the pull request newer than it (`hub.core_pull.read_at`,
-- `hub.pull_record_pull.read_at`), else the request ends `failed` with `merge_unconfirmed`.
--
-- Null for every request that never waited so, and for one that waited before this migration: such a request ends
-- `failed`, never `refused`. Additive: the previous hub code neither reads nor writes the column; the history trigger
-- keeps it with the row, as every other column.

ALTER TABLE hub.merge_request ADD COLUMN answered_at timestamptz;
