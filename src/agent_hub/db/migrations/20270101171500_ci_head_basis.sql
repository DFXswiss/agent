-- 20270101171500_ci_head_basis: the ground a head of the hub's CI controller was taken on
-- requires: 20261230133000_hub_ci_controller
--
-- Every audit row `ci.job` of a head names the ground its checks are booked on (`basis`). The hub read it anew for each
-- row from the task responsible for the pull request at that moment, so a task that took the pull request over while
-- its checks ran gave the rows of one head two grounds. `hub.ci_head.basis` keeps the ground the head was taken on.
--
-- Additive: the column is NULL for a head taken before it, or by the previous hub code, which never names the column;
-- the rows of such a head are written as before (`agent_hub.cicontrol.store._audit`). No audit row is changed.

ALTER TABLE hub.ci_head ADD COLUMN basis text CHECK (basis IN ('pull_request', 'repository_task'));
