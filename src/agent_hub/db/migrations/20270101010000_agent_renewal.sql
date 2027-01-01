-- 20270101010000_agent_renewal: the short-lived renewal of an agent's full access, signed by its person's identity (ADR-4880)
-- requires: 20261212103500_orchestrator_vm_claim
-- requires: 20261210092540_row_history
--
-- `hub.agent.fresh_*` is the newest renewal a client of the person stored (`agent_hub.agents.renewal`, 04-crypto.md
-- section 4.20): when it was signed, when it is over, the signature of the person's identity key, and the proof of the
-- signed-in client that made it (`agent_hub.crypto.sessionproof`: the certificate of its session key and that key's
-- signature; no secret). A verifier that does not trust the hub asks for it; the hub only hands it out. All four or
-- none; the hub clears them when it revokes the agent. No check ties them to `state`, so that a revocation by hand
-- keeps working.
--
-- The row history of `hub.agent` watches the new columns as every other column of the table but its secrets and
-- `last_used_at` (`agent_hub.storage.history`): the trigger is created again with the longer list. Every change is
-- additive: the previous hub code starts on this schema and ignores the columns.

ALTER TABLE hub.agent ADD COLUMN fresh_issued_at timestamptz NULL;
ALTER TABLE hub.agent ADD COLUMN fresh_until timestamptz NULL;
ALTER TABLE hub.agent ADD COLUMN fresh_sig bytea NULL CHECK (octet_length(fresh_sig) = 64);
ALTER TABLE hub.agent ADD COLUMN fresh_client jsonb NULL CHECK (jsonb_typeof(fresh_client) = 'object');
ALTER TABLE hub.agent ADD CONSTRAINT agent_fresh_check
  CHECK ((fresh_issued_at IS NULL) = (fresh_until IS NULL) AND (fresh_until IS NULL) = (fresh_sig IS NULL)
    AND (fresh_sig IS NULL) = (fresh_client IS NULL));

DROP TRIGGER agent_history ON hub.agent;
CREATE TRIGGER agent_history AFTER UPDATE OR DELETE ON hub.agent
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('user,session', 'user_id,session_id', 'id', 'bundle_ct,user_ct,handover_ct,handover_sig,claim_hash,nonce', 'user_id,kem_pub,sig_pub,state,label_ct,claim_misses,source,source_net,created_at,expires_at,confirmed_at,claimed_at,revoked_at,replaces,remote,own_identity,held_identity,gen,cert,session_id,revoked_reason,device_id,device_sig,vm_claim,vm_claim_at,vm_claim_outcome,vm_claim_missing_since,fresh_issued_at,fresh_until,fresh_sig,fresh_client', '');
