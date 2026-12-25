-- 20261225014115_org_rotation_record: the records of a rotation of an organization's credential key uploaded in parts (ADR-1882, ADR-1892)
--
-- An organization with more than 222 records uploads them sealed again under the next epoch in parts
-- (`agent_hub.subscriptions.orgowned.put_rotation_records`), so no request checks hundreds of signatures (ADR-1191).
-- `finish_rotation` then switches the key and writes every record from here in one transaction; until then the records
-- in `hub.credential` stay as they are.
--
-- - One row per person, rotation and record. `user_id` is the admin, also when the admin's own agent uploaded the
--   record (an agent acts for its user). A row is written only after the hub checked the record's signature under
--   `author_key`, the key the signer had then. Nothing changes a row.
-- - `credential_id` names a record without a foreign key: a record removed meanwhile makes the rotation incomplete,
--   which the switch refuses, and the removal itself waits for nothing.
-- - `subscriptions.prune_rotations` removes the rows of a finished rotation and those older than an hour.
--
-- Additive only: a new table, empty. The previous hub code neither reads nor writes it.

CREATE TABLE hub.org_rotation_record (
  org_id        uuid        NOT NULL REFERENCES hub.org (id),
  user_id       uuid        NOT NULL,
  rotation_id   uuid        NOT NULL,
  credential_id uuid        NOT NULL,
  kind          text        NOT NULL,
  version       integer     NOT NULL,
  epoch         integer     NOT NULL,
  header_text   text        NOT NULL,
  ct            bytea       NOT NULL,
  sig           bytea       NOT NULL,
  author_key    bytea       NOT NULL,
  created_at    timestamptz NOT NULL,
  PRIMARY KEY (org_id, user_id, rotation_id, credential_id)
);

REVOKE ALL ON hub.org_rotation_record FROM PUBLIC;
GRANT SELECT, INSERT, DELETE ON hub.org_rotation_record TO {writer};
