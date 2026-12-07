-- The wipe of a closed task from this device (ADR-724, `agent_runner.taskwipe`).
--
-- One row per task the hub's desired state named closed (`task_closed: true`) whose traces this device has not wiped
-- yet. `closed_at` is when this device first saw it closed; `state` is `waiting` while a precondition holds (`reason`
-- names it: a session, a VM, an upload or a report the hub is still owed) and `failed` after a failed attempt or a
-- wait longer than the hold (`reason` the closed code, never content); `attempts` counts the failed attempts and
-- `next_at` is the earliest next attempt. The row is deleted in the transaction that deletes the task's last rows and
-- writes the audit `runner.task_wiped`, and when the task is reopened. It holds the task's ID and codes only.
CREATE TABLE runner.task_wipe (
    task_id uuid PRIMARY KEY,
    closed_at timestamptz NOT NULL,
    state text NOT NULL DEFAULT 'waiting' CHECK (state IN ('waiting', 'failed')),
    reason text CHECK (reason ~ '^[a-z][a-z0-9_]{0,63}$'),
    attempts integer NOT NULL DEFAULT 0 CHECK (attempts >= 0),
    next_at timestamptz NOT NULL
);
