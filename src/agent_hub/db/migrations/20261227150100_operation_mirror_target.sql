-- 20261227150100_operation_mirror_target: what a reading GitHub operation asks the hub's mirror for (ADR-2032 S9, #3069)
-- requires: 20261227150000_github_mirror_lost_facts
--
-- `operation.mirror_target`: the SHA-256 of the repository and of the number or ref an operation reads, as its
-- registration names it (`agent_hub.ghmirror.sessionread.target`). The routes of the mirror answer an operation only
-- for exactly that object. A digest, because the parameters of an operation are sealed for the hub and a repository it
-- does not serve is none of its business. NULL for every other operation and for a runner before `limits.api` 17: the
-- mirror answers neither, and the device reads GitHub as before. Set with the row and never changed (the table stays
-- `kept`, E-66). The check is `NOT VALID`: every existing row holds NULL, so no scan runs under the lock.

ALTER TABLE hub.operation ADD COLUMN mirror_target bytea NULL;
ALTER TABLE hub.operation ADD CONSTRAINT operation_mirror_target
  CHECK (mirror_target IS NULL OR octet_length(mirror_target) = 32) NOT VALID;
