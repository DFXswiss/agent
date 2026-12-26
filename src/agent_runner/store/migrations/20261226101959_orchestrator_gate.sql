-- 20261226101959_orchestrator_gate: Which VM serves a session's claimed orchestrator, and since when its prompts are held
-- requires: 20261212103501_orchestrator_claim
--
-- `runner.orchestrator.confirmed_vm_id` is the VM in which this device last found or put the claim of the session's
-- pairing (ADR-320 section 4): only a session that runs on this VM has its orchestrator's tools. `held_vm_id` and
-- `held_since` are the VM on which the session's prompts are held because it serves no claim yet, and since when, so a
-- restart of the runner never starts the time of the hold again. All three are NULL for a new pairing.
--
-- A claim measured before this change is confirmed on the VM its kept state was read from, so an update of the runner
-- holds no prompt of a session that did not move; a claim without a kept state is confirmed by the next measure.
ALTER TABLE runner.orchestrator ADD COLUMN confirmed_vm_id text NULL;
ALTER TABLE runner.orchestrator ADD COLUMN held_vm_id text NULL;
ALTER TABLE runner.orchestrator ADD COLUMN held_since timestamptz NULL;
UPDATE runner.orchestrator o SET confirmed_vm_id = k.vm_id
    FROM runner.orchestrator_state k
    WHERE k.session_id = o.session_id AND k.pairing_id = o.pairing_id AND o.claim = 'claimed';
