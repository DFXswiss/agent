-- 20261231221100_workvm_unheard: the failures of a work VM its session did not get, kept over a restart of the runner
-- requires: 20261226224858_workvm_placed
--
-- A task volume that did not open (`volume`) or a stopped VM that did not start (`resume`) after its call had ended is
-- told once to the next call of the VM within 120 s (`agent_runner.workvm.manager.UnheardStore`). One row per VM and
-- kind: the sentence of the tool error, which names the VM and its device, and when it failed. The row goes when the
-- next call takes it, when the volume opened or the VM started again, and with the row of the VM. Additive.
CREATE TABLE runner.workvm_unheard (
    workvm_id text NOT NULL REFERENCES runner.workvm (id) ON DELETE CASCADE,
    kind text NOT NULL CHECK (kind IN ('volume', 'resume')),
    message text NOT NULL,
    failed_at timestamptz NOT NULL,
    PRIMARY KEY (workvm_id, kind)
);
