-- 20261219180336_central_ended: the central executor records the operations it ended without running them, and the version of each kept copy (ADR-538 section 4b point 8)
-- requires: 20261216230556_central_kept
--
-- `runner.central_ended`: a central executor ends every operation the hub routed to it that it does not run (no kept
-- items of its pre-check, items or a boot key that do not belong to it, an upward transfer, a type not executed yet)
-- with a result event and a transition in its outbox (`agent_runner.central.execution`). This row, written in the same
-- transaction, makes that end exactly once across a restart of the daemon while the hub still lists the operation. It
-- holds IDs and a closed error code only, never content (rule E-62). A row goes 30 minutes after it was written once a
-- whole list of `central.operations` no longer names its operation; the time is the executor's clock. Only a central
-- executor writes it; on a runner device of the platform it stays empty (doctor `hardware_only`).
--
-- `runner.central_kept_copy.version`: counted up with every newer result of an operation kept over its copy, so the note
-- that the post of a copy is no longer due changes only the copy that was posted (`Kept.settle`), never a newer one kept
-- meanwhile (the race set aside in pull request #1462). Existing rows start at 1.
ALTER TABLE runner.central_kept_copy ADD COLUMN version bigint NOT NULL DEFAULT 1 CHECK (version >= 1);

CREATE TABLE runner.central_ended (
    operation_id uuid PRIMARY KEY,
    session_id uuid NOT NULL,
    error_code text NOT NULL CHECK (error_code ~ '^[a-z_]{1,64}$'),
    ended_at timestamptz NOT NULL
);
CREATE INDEX central_ended_at ON runner.central_ended (ended_at);
