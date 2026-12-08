-- The wipe of a closed task from this device (ADR-776, `agent_runner.taskwipe`).
--
-- One row per task the hub named closed (`task_closed: true` of the desired state, or `closed` from `GET
-- /v1/device/tasks/{task}`) or no longer lets the device read (`404`) whose traces this device has not wiped yet;
-- `learned` says which (`closed`, `gone`: the audit of a `gone` task names it only as its target). `closed_at` is when this device first saw it closed; `state` is `waiting` while a precondition holds (`reason`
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
    next_at timestamptz NOT NULL,
    learned text NOT NULL DEFAULT 'closed' CHECK (learned IN ('closed', 'gone'))
);

-- The tasks that used each kept GitHub archive (`<home>/github-archives/<name>.tar`, `github.archives.plain`): the
-- wipe of a task removes each archive no other task of this device used (ADR-776 section 4). Recorded before the
-- archive is taken; a caller without a task records nothing (its archive is downloaded again when it went).
CREATE TABLE runner.github_archive_use (
    name text NOT NULL CHECK (name ~ '^[0-9a-f]{64}$'),
    task_id uuid NOT NULL,
    PRIMARY KEY (name, task_id)
);
CREATE INDEX github_archive_use_task ON runner.github_archive_use (task_id);

-- The tasks whose checkpoints left out each blob of the encrypted blob store (`<contexts>/blobs`,
-- `contexts.gitpart.Blobs`): every blob of the bases of a checkpoint, recorded before its reduction. The wipe of a task
-- removes each blob no other task of this device used, under the store's exclusive lock.
CREATE TABLE runner.context_blob_use (
    sha text NOT NULL CHECK (sha ~ '^([0-9a-f]{40}|[0-9a-f]{64})$'),
    task_id uuid NOT NULL,
    PRIMARY KEY (sha, task_id)
);
CREATE INDEX context_blob_use_task ON runner.context_blob_use (task_id);
