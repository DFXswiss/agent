-- 20261223105840_operation_refusal_reason: the reason of a refused reviewer of the second program, kept in the operation's row (DFXswiss/intern#787)
-- requires: 20261216063512_operation_handover
--
-- A `subagent.request` for the reviewer of a base's preferred Review 2 model (ADR-1882 decision 4) is refused
-- `combination_unavailable` because the task read production logs (`logs_read`, ADR-775 section 3), because neither the
-- task's organization nor its owner holds a record of the program's family (`credential_missing`), or because no
-- device but the parent's announces the program's runtime and `capacity.move` with room (`no_device`). Until now the
-- session read only the code's generic sentence and the task's attention nothing at all.
--
-- The registration writes the reason into the operation's own row in the transaction that writes the decision
-- (`agent_hub.operations.register._write_decision`), so a repetition answers it again (`_replay`, which reads the row
-- anyway) and the task's attention derives `blocked/review2_<reason>` from the row its rule 3b reads anyway
-- (`agent_hub.attention.store._LAST_TURN`): no new statement and no new index (ADR-1191). NULL for every other
-- operation, also for every row written before.
--
-- Additive: the column is nullable without a default, so adding it rewrites no row; its check is added NOT VALID, so
-- no row is read under the table's lock (every existing row is NULL and passes it). The previous hub code never names
-- the column.

ALTER TABLE hub.operation ADD COLUMN refusal_reason text;
ALTER TABLE hub.operation ADD CONSTRAINT operation_refusal_reason_check
  CHECK (refusal_reason IN ('logs_read', 'credential_missing', 'no_device')) NOT VALID;
