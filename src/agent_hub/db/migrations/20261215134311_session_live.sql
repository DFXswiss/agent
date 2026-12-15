-- 20261215134311_session_live: a partial index of the live sessions keeps the reads of the access orders of live sessions within 100 ms
--
-- The access orders a runner carried out of the live sessions (`agent_hub.models.limits._SESSIONS`, `_UNDECIDED`,
-- `_UNSERVED`; `agent_hub.models.occasions._WITHOUT_ORGS`) are found by the access key each order stands for
-- (`limits.ACCESS_KEY`, `LIMIT_KEY`), an expression of the order, its session, its device and, for a task pinned to a
-- further program's family, a sub-select on `hub.task_combination`: no index can hold it. Without this index such a
-- read joins every order ever made (`hub.session_access` keeps one row per session, never deleted, E-66) and computes
-- the key of each; with it the read starts from the live sessions only, a small set at any size of the history, and
-- reaches their orders by the primary key (rule E-87, ADR-1191). The predicate is the one these reads name
-- (`state NOT IN ('stopped', 'failed')`), so the planner can use the index for them.
-- Additive: the previous hub code starts on this schema.

CREATE INDEX session_live ON hub.session (id) WHERE state NOT IN ('stopped', 'failed');
