-- CI VMs (docs/platform/spec/16-ci-runners.md section 18.1; decisions D-12 and D-13).
--
-- A CI VM is a `runner.workvm` row of scope `ci`: one fresh VM per check of a pull request head, run by the platform
-- itself (no GitHub Actions). `task_id`, `org_id` and `wg_id` name the task the check belongs to (the task of the pull
-- request a session of the platform created), `session_id` and `requested_by` the session that bears its runtime (the
-- session that created the pull request). New teardown reason: `ci_ended` (the check ended, whatever its state).
ALTER TABLE runner.workvm DROP CONSTRAINT workvm_scope_check;
ALTER TABLE runner.workvm DROP CONSTRAINT workvm_delete_reason_check;
ALTER TABLE runner.workvm
    ADD CONSTRAINT workvm_scope_check CHECK (scope IN ('task', 'session', 'run', 'browser', 'login', 'ci')),
    ADD CONSTRAINT workvm_delete_reason_check CHECK (delete_reason IN ('released', 'idle', 'session_ended',
        'task_closed', 'failed', 'restart', 'run_ended', 'credit_exhausted', 'session_paused', 'browser_closed',
        'browser_idle', 'vm_lost', 'login_ended', 'ci_ended'));
