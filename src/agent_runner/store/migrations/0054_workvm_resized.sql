-- The work VM size comes from the script (docs/platform/spec/13-work-vm.md section 2.1, ADR-390).
--
-- New teardown reason: `resized` (the VM of a scope was smaller than the resource declaration of a job's script and
-- was replaced by a VM of the needed size).
ALTER TABLE runner.workvm DROP CONSTRAINT workvm_delete_reason_check;
ALTER TABLE runner.workvm
    ADD CONSTRAINT workvm_delete_reason_check CHECK (delete_reason IN ('released', 'idle', 'session_ended',
        'task_closed', 'failed', 'restart', 'run_ended', 'credit_exhausted', 'session_paused', 'browser_closed',
        'browser_idle', 'vm_lost', 'login_ended', 'ci_ended', 'resized'));

-- `test_run.resources`: the declared need, the size and the reason of the run (`workvm_resources` of
-- `contracts/ops/objects.json`), written when the run starts, so a run ended after a restart still names them.
ALTER TABLE runner.test_run ADD COLUMN resources jsonb;
