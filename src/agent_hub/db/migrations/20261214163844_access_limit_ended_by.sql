-- 20261214163844_access_limit_ended_by: The newer fact that ended a limit of a model access, and the end of a block of a record that works again (ADR-818 section 6)
-- requires: 20261210100510_access_limits
--
-- `hub.access_limit.ended_by`: the newer fact that set `ended_at` (`agent_hub.models.limits`), so a history of the
-- limits shows why one ended - `reading` (a readable reading of the access taken after the limit), `success` (an
-- answered request of a session the hub ordered onto the record, after the block); `version` is allowed for a later
-- end by a new version of the record. NULL: the limit has not ended by a newer fact, or it ended before this column
-- existed, or by the stored record of an own subscription. An end is set once, together with `ended_at`.
--
-- A block of a record of the organization now ends when the record's current version is shown to work after the
-- block, and a block made within 24 hours after a reading ended an earlier block of the same version holds against
-- readings (the hub reads `ended_by` for that). The change is additive: the previous hub code starts on this schema
-- and never reads the column.
ALTER TABLE hub.access_limit ADD COLUMN ended_by text NULL
  CHECK (ended_by IS NULL OR (ended_by IN ('reading', 'success', 'version') AND ended_at IS NOT NULL));
