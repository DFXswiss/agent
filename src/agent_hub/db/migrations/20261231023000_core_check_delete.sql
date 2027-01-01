-- 20261231023000_core_check_delete: the hub may take back a check run's row under a key that no longer holds (ADR-3794)
-- requires: 20261214110324_core_pulls
--
-- A check run whose App proves nothing is kept in `hub.core_check` under a `workflow` of its own
-- (`agent_hub.pulls.derive.apart`), every other one under its workflow or ''. The proof may change while the run goes
-- on. The run then belongs under the other key, where the row of an older run of its name may stand already, so one of
-- the two rows has to go (`agent_hub.pulls.handoff.write_check`, `agent_hub.automerge.hubfacts._merge_checks`).
--
-- Nothing is lost (E-66): the trigger `core_check_history` of `20261214110324_core_pulls` copies a deleted row into
-- `hub.row_history`, as it copies an overwritten one. Additive: no row is written, and the previous hub code deletes none.

GRANT DELETE ON hub.core_check TO {writer};
