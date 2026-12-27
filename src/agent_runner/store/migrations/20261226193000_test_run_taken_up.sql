-- 20261226193000_test_run_taken_up: an operation may have several test runs (PR 3021)
--
-- A run a restart of the runner really lost ends `error` (`restart`), and the same operation starts it again as a new run
-- (`agent_runner.workvm.testrun`, "After a restart"). So `operation_id` is no longer unique; the index serves the look for
-- the runs of one operation. What the next runner needs to go on with a run is no column: it lies sealed with the task's
-- key next to the result files (`agent_runner.workvm.runkeep`).
ALTER TABLE runner.test_run
    DROP CONSTRAINT test_run_operation_id_key;
CREATE INDEX test_run_operation ON runner.test_run (operation_id, started_at);
