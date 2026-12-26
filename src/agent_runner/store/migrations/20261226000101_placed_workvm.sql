-- 20261226000101_placed_workvm: the work VM the hub placed on this device for a session of any device (ML-18)
--
-- A `runner.workvm` row of scope `placed` (`agent_runner.workvm.placed_target`, ML-18 of
-- docs/platform/runner-host-inventory.md): `session_id` and `requested_by` name the session the VM belongs to, `task_id`,
-- `org_id` and `wg_id` its task, as the hub's order names them; the session need not have a row on this device. New
-- teardown reason: `placement_ended` (the placement ended, whatever ended it). Both checks only widen.
ALTER TABLE runner.workvm DROP CONSTRAINT workvm_scope_check;
ALTER TABLE runner.workvm DROP CONSTRAINT workvm_delete_reason_check;
ALTER TABLE runner.workvm
    ADD CONSTRAINT workvm_scope_check CHECK (scope IN ('task', 'session', 'run', 'browser', 'login', 'ci', 'placed')),
    ADD CONSTRAINT workvm_delete_reason_check CHECK (delete_reason IN ('released', 'idle', 'session_ended',
        'task_closed', 'failed', 'restart', 'run_ended', 'credit_exhausted', 'session_paused', 'browser_closed',
        'browser_idle', 'vm_lost', 'login_ended', 'ci_ended', 'resized', 'placement_ended'));
