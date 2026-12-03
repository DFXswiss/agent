-- 20261203152017_personal_rules_per_workgroup: a user's personal rules per workgroup (ADR-478 section 3; 02-data-model.md
-- section 2.7).
--
-- A user may hold several `personal_rules` records like several `mailbox` records (ADR-099): the primary one stays the
-- general record of ADR-344 that the endpoints from before address, every further one is the user's record for one
-- workgroup. Existing rows are all primary already, so nothing changes for anybody.
-- `personal_rules_use` is the plaintext mirror of the workgroup sealed in such a record (`wg`), sent by the owner's
-- client. The hub uses it only to keep one record per user and workgroup and to answer a device the record of one
-- workgroup; the runner acts on the sealed `wg` only. It goes with its record.

ALTER TABLE hub.credential DROP CONSTRAINT credential_primary_check;
ALTER TABLE hub.credential ADD CONSTRAINT credential_primary_check
  CHECK (is_primary OR kind IN ('github', 'claude_subscription', 'mailbox', 'personal_rules'));

CREATE TABLE hub.personal_rules_use (
  credential_id uuid        PRIMARY KEY REFERENCES hub.credential (id) ON DELETE CASCADE,
  owner_id      uuid        NOT NULL,
  wg_id         uuid        NOT NULL,
  set_at        timestamptz NOT NULL,
  UNIQUE (owner_id, wg_id)
);

REVOKE ALL ON hub.personal_rules_use FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE, DELETE ON hub.personal_rules_use TO {writer};
