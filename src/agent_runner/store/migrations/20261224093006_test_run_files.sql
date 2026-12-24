-- 20261224093006_test_run_files: the result files of test runs a device keeps for later runs of the task (ADR-2488)
--
-- One row per archive `<runner home>/run-files/<task>.<run>.tar` (`agent_runner.workvm.resultfiles.Kept`): references,
-- size and times, never a path or content of a file. A test run of the same task reads it by the run (`take`), the size
-- of a task's archives bounds the next one (`_store`), and the archives go after `kept_until` (`sweep`) or with the
-- task's wipe, which finds the row by its `task_id`.
CREATE TABLE runner.test_run_files (
    run_id text PRIMARY KEY CHECK (run_id ~ '^tr-[0-9a-f]{12}$'),
    task_id uuid NOT NULL,
    bytes bigint NOT NULL CHECK (bytes >= 0),
    kept_at timestamptz NOT NULL,
    kept_until timestamptz NOT NULL CHECK (kept_until > kept_at)
);
CREATE INDEX test_run_files_task ON runner.test_run_files (task_id);
CREATE INDEX test_run_files_until ON runner.test_run_files (kept_until);
