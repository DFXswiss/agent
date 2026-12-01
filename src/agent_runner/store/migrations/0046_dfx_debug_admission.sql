-- Admission of `dfx.debug` queries (ADR-110 section 6, `agent_runner/dfxdebug/limits.py`): the runner's pre-check
-- decides one query of a task owner at a time under a transaction lock on the owner and marks an admitted query with
-- the time of its admission. Only admitted queries count for the bounds at once and per minute, so a query refused by
-- the guest, the access check or the bound never counts, and the order in which queries were created or committed
-- does not matter.
ALTER TABLE runner.operation ADD COLUMN dfx_admitted_at timestamptz;
