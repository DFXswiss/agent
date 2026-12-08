-- 0096_context_chunk_autovacuum: autovacuum frees the space of pruned checkpoint chunks promptly (ADR-111 addendum).
--
-- A checkpoint is rewritten whole on every save (2 MiB chunks, sealed, stored out of line in the table's TOAST) and the
-- commit deletes the one it supersedes, so `hub.context_chunk` turns over gigabytes per hour while only a few tasks
-- work. With the server default (`autovacuum_vacuum_scale_factor` 0.2) the TOAST table was vacuumed only after a fifth
-- of its rows were dead - about 5 GB at 13 million TOAST rows - and the file grew to the high-water mark of live plus
-- dead chunks: 78 GB for 43 GB of live chunks on the production hub on 2026-12-08. Fixed thresholds instead of a share
-- vacuum the table and its TOAST once about 200 MB are dead (a TOAST row holds about 2 KB, a chunk row 2 MiB), so new
-- chunks reuse the space of the pruned ones and the file stays near its live size. The settings are storage parameters
-- only: no rewrite, a SHARE UPDATE EXCLUSIVE lock for the moment of the change. Giving back the space already lost is
-- `agent-hub storage-reclaim --table context_chunk` (runbook hub-storage, section 4).

ALTER TABLE hub.context_chunk SET (
    autovacuum_vacuum_scale_factor = 0,
    autovacuum_vacuum_threshold = 100,
    toast.autovacuum_vacuum_scale_factor = 0,
    toast.autovacuum_vacuum_threshold = 100000
);
