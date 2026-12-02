-- 0070_context_start_failures: checkpoints whose restored start failed (`agent_hub.contexts.start_failures`).
--
-- One row per main session whose start failed (`sandbox_failed` or `agent_start_failed`) before the agent it restored
-- from checkpoint `object_id` ran - the runner names that checkpoint in the failed transition (`restored_object`). The
-- device state does not offer that checkpoint to the next main session of the task, and never again after two such
-- rows. No foreign key, like `session.restore_object`: the rows go with their task. No column carries content.

CREATE TABLE hub.context_start_failure (
    session_id uuid PRIMARY KEY,
    task_id uuid NOT NULL,
    object_id uuid NOT NULL,
    failed_at timestamptz NOT NULL
);

CREATE INDEX context_start_failure_object ON hub.context_start_failure (task_id, object_id);

GRANT SELECT, INSERT, UPDATE, DELETE ON hub.context_start_failure TO {writer};
