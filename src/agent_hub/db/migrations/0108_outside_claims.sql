-- 0108_outside_claims: a device claims a session's start or resume outside the permitted model access before it
-- makes it, so the hub never runs a production log query for a task while such a start is in flight (ADR-775 section
-- 3, LOKI-02; 02-data-model.md section 2.4).
--
-- `outside_claimed_at` is the hub's time of the newest claim the device of the session made for it
-- (`POST /v1/device/loki/claim`), `outside_claim_position` the position of the device's outbox at that claim while the
-- claim is open. The hub grants a claim only while no log query of the task answered or is open, and refuses a log
-- query while a session of the task holds an open claim; the claim closes (the position is cleared) when the hub
-- applies a transition of the session that changes its state, other than `resuming`, that the device wrote after it
-- (a higher position), so a report the device wrote before the claim, or a resync of the current state, never closes
-- it.
--
-- Every change is additive: the previous hub code starts on this schema and ignores the new columns.

ALTER TABLE hub.session ADD COLUMN outside_claimed_at timestamptz NULL;
ALTER TABLE hub.session ADD COLUMN outside_claim_position bigint NULL CHECK (outside_claim_position >= 0);
