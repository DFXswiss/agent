-- 20261210090917_job_memory: the memory timeline of every job of a work VM (JOB-TIMELINE; `workvm/jobmemory.py`,
-- 08-monitoring.md section 4.1): `runner.outbox` accepts the item `job_memory` (one item per ended job: its memory
-- sampled in the VM from start to end, with its peak and OOM kills).
-- requires: 0073_child_prompt_item
ALTER TABLE runner.outbox DROP CONSTRAINT outbox_item_kind_check;
ALTER TABLE runner.outbox ADD CONSTRAINT outbox_item_kind_check CHECK (
    item_kind IN (
        'event', 'session_transition', 'vm_state', 'operation_transition', 'usage', 'quota', 'metrics',
        'audit', 'wrap', 'runtime', 'operator_quota', 'dfx_key_state', 'dfx_key_issued', 'dfx_key_usage',
        'session_wait', 'session_release', 'child_prompt', 'job_memory'
    )
);
