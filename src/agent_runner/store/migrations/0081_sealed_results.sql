-- The results and answers of operations, and the outbox items of a task, sealed with the key of their task (ADR-776
-- section 2a, `agent_runner.operations.records`, `agent_runner.taskkeys`).
--
-- `result_ct` and `answer_ct` hold `nonce || AES-256-GCM` of the whole result and answer under the task's own key, which
-- lives outside the store (`<home>/keys/tasks/<task>.key`) and which the task's wipe destroys: what PostgreSQL keeps of a
-- deleted row - dead row versions, WAL, a clone of the store - can then no longer be opened. `result` keeps only the
-- reference keys other rows are found by (numbers, SHAs, branch names, run IDs; `{}` for every other type) and `answer`
-- only `{operation_id, status}`. Rows written before this migration have no ciphertext and keep their columns.
ALTER TABLE runner.operation ADD COLUMN result_ct bytea, ADD COLUMN answer_ct bytea;

-- The outbox keeps an event draft of a task with its body sealed with the task's key and the push's sealed event of
-- it sealed with that key as well (`agent_runner.taskseal`). `task_tag` is the SHA-256 of a fixed prefix and the
-- task's ID (`taskseal.tag`; never the ID): the wipe of the task waits while an item of it is left (also
-- an acknowledged one, until the retention prunes it: a restored hub may ask for it again) or still held, since after
-- the wipe no key opens it. NULL: an item without a task.
ALTER TABLE runner.outbox ADD COLUMN task_tag bytea;
ALTER TABLE runner.outbox_held ADD COLUMN task_tag bytea;
CREATE INDEX outbox_task_tag ON runner.outbox (task_tag) WHERE task_tag IS NOT NULL;
CREATE INDEX outbox_held_task_tag ON runner.outbox_held (task_tag) WHERE task_tag IS NOT NULL;
