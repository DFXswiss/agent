-- 20261212103500_orchestrator_vm_claim: the claim of a session orchestrator in its VM as its device measured it (ADR-320 section 4)
-- requires: 20261210100511_access_orders
-- requires: 20261210092540_row_history
--
-- `hub.agent.vm_claim` is what the session's device last reported of the active orchestrator's claim in the session's
-- VM (the outbox item `orchestrator_claim`, `agent_hub.agents.orchestrator.report_claim`): `claimed` (the guest serves
-- the orchestrator), `missing` (not claimed in the VM, the device keeps the state: the hub orders its restore) or
-- `lost` (not claimed, nothing kept: the agent was revoked); `vm_claim_at` the device time of that report,
-- `vm_claim_outcome` the outcome of the device's last restore the hub ordered, `vm_claim_missing_since` the hub's time
-- from which the bound of the restore runs (`orchestrator.RESTORE_BOUND_SECONDS`, counted only while the session runs):
-- the first `missing` report without a `claimed` one between, or the session's later return into `working`/`idle` from
-- a pause (`orchestrator.resumed`); set whenever the claim is `missing`, kept when it becomes `lost`, cleared by
-- `claimed`. NULL while nothing was reported - every pairing before this change, and the previous hub code never reads
-- them.
--
-- The outbox receipts accept the item kind `orchestrator_claim`. The row history of `hub.agent` watches the new
-- columns as every other column of the table but its secrets and `last_used_at` (`agent_hub.storage.history`): the
-- trigger is created again with the longer list. Every change is additive.

ALTER TABLE hub.agent ADD COLUMN vm_claim text NULL CHECK (vm_claim IN ('claimed', 'missing', 'lost'));
ALTER TABLE hub.agent ADD COLUMN vm_claim_at timestamptz NULL;
ALTER TABLE hub.agent ADD COLUMN vm_claim_outcome text NULL CHECK (vm_claim_outcome ~ '^[a-z][a-z0-9_]{{0,63}}$');
ALTER TABLE hub.agent ADD COLUMN vm_claim_missing_since timestamptz NULL;
ALTER TABLE hub.agent ADD CONSTRAINT agent_vm_claim_at_check CHECK ((vm_claim IS NULL) = (vm_claim_at IS NULL));
ALTER TABLE hub.agent ADD CONSTRAINT agent_vm_claim_missing_check
  CHECK (vm_claim IS DISTINCT FROM 'missing' OR vm_claim_missing_since IS NOT NULL);

ALTER TABLE hub.outbox_receipt DROP CONSTRAINT outbox_receipt_item_kind_check;
ALTER TABLE hub.outbox_receipt ADD CONSTRAINT outbox_receipt_item_kind_check CHECK (item_kind IN (
  'event', 'session_transition', 'vm_state', 'operation_transition', 'usage', 'quota', 'metrics', 'audit', 'wrap',
  'runtime', 'operator_quota', 'dfx_key_state', 'dfx_key_issued', 'dfx_key_usage', 'session_wait',
  'session_release', 'child_prompt', 'job_memory', 'access_observation', 'access_refused', 'orchestrator_claim'));

DROP TRIGGER agent_history ON hub.agent;
CREATE TRIGGER agent_history AFTER UPDATE OR DELETE ON hub.agent
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('user,session', 'user_id,session_id', 'id', 'bundle_ct,user_ct,handover_ct,handover_sig,claim_hash,nonce', 'user_id,kem_pub,sig_pub,state,label_ct,claim_misses,source,source_net,created_at,expires_at,confirmed_at,claimed_at,revoked_at,replaces,remote,own_identity,held_identity,gen,cert,session_id,revoked_reason,device_id,device_sig,vm_claim,vm_claim_at,vm_claim_outcome,vm_claim_missing_since', '');
