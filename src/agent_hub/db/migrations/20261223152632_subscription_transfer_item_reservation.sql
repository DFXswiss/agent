-- 20261223152632_subscription_transfer_item_reservation: the pending item of a record is found by its own partial index (the reservation of a program login, ADR-1882 amendment)
-- requires: 20261221110000_subscription_transfer
--
-- ADR-1882 as amended on 2026-12-23: a start of a transfer of the person's subscription login of the second program
-- looks up the pending items of that record (`agent_hub.subscriptions.orgowned._PENDING_PROGRAM`, the reservation of
-- the login). `subscription_transfer_item_credential` holds every item of a record, also its finished history, and
-- `subscription_transfer_item_pending` is keyed by the new owner; this index holds exactly the pending items by
-- record, so the lookup reads only them however long the record's history grows. One new index, nothing else: an
-- older hub never reads it.

CREATE INDEX subscription_transfer_item_credential_pending
  ON hub.subscription_transfer_item (credential_id) WHERE state = 'pending';
