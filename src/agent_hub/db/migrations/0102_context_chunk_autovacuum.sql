-- 0102_context_chunk_autovacuum: autovacuum keeps up with the churn of the context checkpoints (ADR-111 addendum
-- 2026-12-07).
--
-- Every commit of a checkpoint deletes the task's previous one (`AGENT_HUB_CONTEXT_KEEP` 1), and the retention job
-- deletes those of closed tasks: the chunks' TOAST table holds millions of tuples, and with the default scale factor
-- (0.2) autovacuum waited for millions of dead ones and then ran for many minutes at the default cost limit, while new
-- chunks grew the file instead of reusing the space. Here autovacuum starts after 2 % dead tuples (plus 1000) on the
-- chunk table, its TOAST table and the object table, and works ten times as much per cost round (2000 instead of
-- 200; the delay between rounds stays). Space of deleted rows is reused sooner; nothing is rewritten.
--
-- `ALTER TABLE ... SET (...)` of storage parameters takes a SHARE UPDATE EXCLUSIVE lock for a moment: reads and writes
-- of the tables go on; only a concurrent VACUUM or schema change of the same table waits (a running autovacuum of the
-- table is cancelled by it and starts again with the new settings). No VACUUM FULL, no rewrite, no data change. The
-- previous hub code runs unchanged on this schema.

ALTER TABLE hub.context_chunk SET (
    autovacuum_vacuum_scale_factor = 0.02,
    autovacuum_vacuum_threshold = 1000,
    autovacuum_vacuum_cost_limit = 2000,
    toast.autovacuum_vacuum_scale_factor = 0.02,
    toast.autovacuum_vacuum_threshold = 1000,
    toast.autovacuum_vacuum_cost_limit = 2000
);

ALTER TABLE hub.context_object SET (
    autovacuum_vacuum_scale_factor = 0.02,
    autovacuum_vacuum_threshold = 1000
);
