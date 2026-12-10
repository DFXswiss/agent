-- 0107_outside_claims: a device claims a session's start or resume outside the permitted model access before it
-- makes it, so the hub never runs a production log query for a task while such a start is in flight (ADR-775 section
-- 3, LOKI-02; 02-data-model.md section 2.4).
--
-- `outside_claimed_at` is the hub's time of the newest claim the device of the session made for it
-- (`POST /v1/device/loki/claim`). The hub grants a claim only while no log query of the task answered or is open, and
-- refuses a log query while a session of the task holds a claim the hub has received no report of since (a
-- `session_transition` other than `resuming` received at or after the claim): both under the lock of the admission.
--
-- Every change is additive: the previous hub code starts on this schema and ignores the new column.

ALTER TABLE hub.session ADD COLUMN outside_claimed_at timestamptz NULL;
