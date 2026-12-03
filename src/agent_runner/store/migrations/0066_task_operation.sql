-- The operations of the device's workgroups by task (any device): operation, task and type of every verified
-- `operation.params` event, so the commits a task created count on every device it runs on, not only on the device
-- that ran the commit (`records.task_commits`; a session that moved devices keeps its own branch head).
CREATE TABLE runner.task_operation (
    operation_id uuid PRIMARY KEY,
    event_id uuid NOT NULL UNIQUE,
    org_id uuid NOT NULL,
    wg_id uuid NOT NULL,
    task_id uuid NOT NULL,
    type text NOT NULL,
    received_at timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX task_operation_task ON runner.task_operation (task_id, type);
