-- 20261228224638_renewal_claim_id: a claim on a renewal gets an identifier, which its return names
-- requires: 20261228114003_renewal_claim
--
-- A device gives a claim back when its request brought no new login (`POST /v1/device/renewal-claims` with `returned`).
-- The row holds only the newest claim of a device on a record, and a return that arrived late ended it, although it
-- was meant for the claim before: another device could then ask the provider while a request was under way. So every
-- claim gets an identifier of its own, the hub answers it, and a return ends the claim it names
-- (`agent_hub.credentials.claims`).
--
-- The column is nullable without a default: a claim of the previous hub code has none, and that code starts on this
-- schema and never reads the column.

ALTER TABLE hub.renewal_claim ADD COLUMN claim_id uuid;
