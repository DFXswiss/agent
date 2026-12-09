-- The results and answers of operations sealed with the key of their task (ADR-776 section 2a,
-- `agent_runner.operations.records`, `agent_runner.taskkeys`).
--
-- `result_ct` and `answer_ct` hold `nonce || AES-256-GCM` of the whole result and answer under the task's own key, which
-- lives outside the store (`<home>/keys/tasks/<task>.key`) and which the task's wipe destroys: what PostgreSQL keeps of a
-- deleted row - dead row versions, WAL, a clone of the store - can then no longer be opened. `result` keeps only the
-- reference keys other rows are found by (numbers, SHAs, branch names, run IDs; `{}` for every other type) and `answer`
-- only `{operation_id, status}`. Rows written before this migration have no ciphertext and keep their columns.
ALTER TABLE runner.operation ADD COLUMN result_ct bytea, ADD COLUMN answer_ct bytea;
