-- 20261223155634_subscription_transfer_item_last_done: the newest done item of a record is found by its own partial index (the way back of a transfer, ADR-1882 amendment)
-- requires: 20261223152632_subscription_transfer_item_reservation
--
-- ADR-1882 as amended on 2026-12-23: a start of the way back of a transfer checks, per record, that its newest done
-- item moved it from the caller to the organization (`agent_hub.subscriptions.orgowned._MOVED_BY`).
-- `subscription_transfer_item_credential` holds every item of a record, also its finished history; this index holds
-- the done items by record, newest first, so the check reads one entry however long the record's history grows. One
-- new index, nothing else: an older hub never reads it.

CREATE INDEX subscription_transfer_item_credential_done
  ON hub.subscription_transfer_item (credential_id, updated_at DESC) WHERE state = 'done';
