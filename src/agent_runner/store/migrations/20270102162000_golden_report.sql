-- 20270102162000_golden_report: a change of the golden images wakes their report, and the outbox accepts the item goldens
-- requires: 20261226141211_run_grant
--
-- The daemon reports the golden images of the device to the hub (`agent_runner.vm.golden_report`, item `goldens`,
-- contracts/changes/VM-STAND.md). `runner.golden` is written by the daemon and by `agent-runner image build`, a process
-- of its own, so the table itself tells of a change: one notification per statement, delivered after the commit.
-- `runner.outbox` accepts the item `goldens`: the check is created again with every kind it accepted before and
-- `goldens`; the kinds of the contract and of this check stay one list. Every change is additive.
CREATE FUNCTION runner.golden_changed() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    PERFORM pg_notify('runner_golden', '');
    RETURN NULL;
END;
$$;
CREATE TRIGGER golden_changed AFTER INSERT OR UPDATE OR DELETE ON runner.golden
    FOR EACH STATEMENT EXECUTE FUNCTION runner.golden_changed();

ALTER TABLE runner.outbox DROP CONSTRAINT outbox_item_kind_check;
ALTER TABLE runner.outbox ADD CONSTRAINT outbox_item_kind_check CHECK (
    item_kind IN (
        'event', 'session_transition', 'vm_state', 'operation_transition', 'usage', 'quota', 'metrics',
        'audit', 'wrap', 'runtime', 'operator_quota', 'dfx_key_state', 'dfx_key_issued', 'dfx_key_usage',
        'session_wait', 'session_release', 'child_prompt', 'job_memory', 'access_observation', 'access_refused',
        'orchestrator_claim', 'relay_key', 'central_channel', 'run_usage', 'goldens'
    )
);
