-- 20270101062213_agent_confirmed_by: the agent that confirmed an agent, so that it ends with it (ADR-5003)
-- requires: 20261212103500_orchestrator_vm_claim
-- requires: 20261210092540_row_history
--
-- `hub.agent.confirmed_by` is the agent of the same person that confirmed this one with its own key and certificate
-- (`v: 4`, 04-crypto.md section 4.7); null where the person confirmed it. The hub follows it upwards for the chain of
-- the certificate (`agent_hub.agents.lineage`) and downwards when it revokes an agent: every agent it confirmed ends in
-- the same transaction. The partial index serves that second way and is empty until the first such agent.
--
-- The row history of `hub.agent` watches the new column, so the trigger is created again with the longer list. Every
-- change is additive: the previous hub code starts on this schema and ignores the column. It then revokes an agent
-- without those it confirmed; the current code ends them at their next act (`lineage.active`).

ALTER TABLE hub.agent ADD COLUMN confirmed_by uuid NULL REFERENCES hub.agent (id);
ALTER TABLE hub.agent ADD CONSTRAINT agent_confirmed_by_check
  CHECK (confirmed_by IS NULL OR (confirmed_by <> id AND own_identity));
CREATE INDEX agent_confirmed_by ON hub.agent (confirmed_by) WHERE confirmed_by IS NOT NULL;

DROP TRIGGER agent_history ON hub.agent;
CREATE TRIGGER agent_history AFTER UPDATE OR DELETE ON hub.agent
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('user,session', 'user_id,session_id', 'id', 'bundle_ct,user_ct,handover_ct,handover_sig,claim_hash,nonce', 'user_id,kem_pub,sig_pub,state,label_ct,claim_misses,source,source_net,created_at,expires_at,confirmed_at,claimed_at,revoked_at,replaces,remote,own_identity,held_identity,gen,cert,session_id,revoked_reason,device_id,device_sig,vm_claim,vm_claim_at,vm_claim_outcome,vm_claim_missing_since,confirmed_by', '');
