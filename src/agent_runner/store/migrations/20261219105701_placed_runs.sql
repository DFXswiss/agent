-- 20261219105701_placed_runs: placed test runs: the attempt of a run on its session's device and the sealed result on its target (rule E-92, ADR-1776)
-- requires: 20261214163001_vm_size_class_tables
--
-- On the session's device: `runner.test_run.placement_id` names the attempt the hub placed the run's VM on (on another
-- device or this one); a restart of the daemon ends such a run `error` (`restart`) as every run, and tells the hub to
-- end the attempt (`agent_runner.workvm.testrun.TestRuns.reconcile`), so nothing runs on for an operation that ended.
--
-- On the device a run is placed on: `runner.placed_result` keeps the run's result, sealed to the source's device key
-- and signed by this device, until the source took it (`T`) or the time the hub keeps it open passed (`keep_until`, the
-- hub's answer to `ended`; empty until the hub answered) - also across a restart of this daemon,
-- so a result whose acknowledgement was lost is offered again and a run is never executed again to recover it
-- (`agent_runner.runplace.target`). Ciphertext only this run's source opens; no copy goes to the hub. A row whose
-- result was taken or whose time passed is deleted.
ALTER TABLE runner.test_run ADD COLUMN placement_id uuid;

CREATE TABLE runner.placed_result (
    placement_id uuid PRIMARY KEY,
    operation_id uuid NOT NULL,
    session_id uuid NOT NULL,
    source uuid NOT NULL,
    sealed bytea NOT NULL CHECK (octet_length(sealed) BETWEEN 48 AND 196608),
    sig text NOT NULL CHECK (sig ~ '^[A-Za-z0-9_-]{86}$'),
    outcome text NOT NULL CHECK (outcome IN ('passed', 'failed', 'error', 'timed_out', 'cancelled')),
    kept_at timestamptz NOT NULL,
    keep_until timestamptz
);
CREATE INDEX placed_result_kept ON runner.placed_result (kept_at);
