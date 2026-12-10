-- The reads of a task this device wiped (ADR-776 section 4, `agent_runner.queries.refetch`).
--
-- The wipe of a closed task deletes its kept read events (`read_event`: prompts, outputs, task whiteboard) and its
-- `task.meta`/`task.agent_name` (`profile_event`). The hub keeps them; a session that reads the task later asks the hub
-- for them again, only into memory. One row per workgroup scope the wiped task had such events in: `task_tag` is the
-- SHA-256 of a fixed prefix and the task ID (`refetch.tag`) - never the ID, so nothing here names the task -,
-- `from_seq` the scope sequence number before its first kept chat or whiteboard event (exclusive) and `upto_seq` the
-- scope's inbox cursor at the wipe: what came later reaches the device by its pull as usual. `title_seq` and
-- `agent_name_seq` are the scope positions of the task's `task.meta` and `task.agent_name` the device kept (NULL: none
-- kept, 0: kept without a position): a read asks the hub for exactly that event (`refetch.latest_name`).
CREATE TABLE runner.read_refetch (
    scope_id uuid NOT NULL,
    task_tag bytea NOT NULL CHECK (octet_length(task_tag) = 32),
    from_seq bigint NOT NULL CHECK (from_seq >= 0),
    upto_seq bigint NOT NULL,
    title_seq bigint CHECK (title_seq >= 0),
    agent_name_seq bigint CHECK (agent_name_seq >= 0),
    PRIMARY KEY (scope_id, task_tag),
    CHECK (upto_seq >= from_seq)
);

-- The prompts this device withdrew of a wiped task: the wipe deletes their `prompt_withdrawal` rows, so it keeps the
-- SHA-256 of a fixed prefix and each withdrawn event ID (`projection.withdrawn_tag`) - never the ID -, and a refetched
-- chat leaves those prompts out as the kept one did (`projection.not_withdrawn`).
CREATE TABLE runner.read_refetch_withdrawn (
    event_tag bytea PRIMARY KEY CHECK (octet_length(event_tag) = 32)
);
