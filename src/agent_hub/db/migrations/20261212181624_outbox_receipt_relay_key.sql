-- 20261212181624_outbox_receipt_relay_key: the outbox receipts accept the item kind relay_key (ADR-538 section 3a)
-- requires: 20261212103500_orchestrator_vm_claim
-- requires: 20261212130513_relay_grants
--
-- A runner that announces `model.relay` sends the outbox item `relay_key` (`agent_hub.central.relay.record_key`); its
-- receipt names the kind like every other item. The check is created again with every kind it accepted before and
-- `relay_key`; the kinds of the contract and of this check stay one list. Every change is additive.

ALTER TABLE hub.outbox_receipt DROP CONSTRAINT outbox_receipt_item_kind_check;
ALTER TABLE hub.outbox_receipt ADD CONSTRAINT outbox_receipt_item_kind_check CHECK (item_kind IN (
  'event', 'session_transition', 'vm_state', 'operation_transition', 'usage', 'quota', 'metrics', 'audit', 'wrap',
  'runtime', 'operator_quota', 'dfx_key_state', 'dfx_key_issued', 'dfx_key_usage', 'session_wait',
  'session_release', 'child_prompt', 'job_memory', 'access_observation', 'access_refused', 'orchestrator_claim',
  'relay_key'));
