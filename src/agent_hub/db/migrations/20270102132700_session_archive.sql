-- 20270102132700_session_archive: what became of the final archive of a subagent's session
-- requires: 0001_hub
-- requires: 20270101060003_session_archive_lock_order
--
-- ADR-5806 step 4 (`agent_hub.contexts.archives`): the device a subagent ran on takes the final export of its
-- conversation when it ends, seals it like a checkpoint and sends it. The archive itself is a row of
-- `hub.context_object` under the subagent's own session; these columns keep what the hub knows about it, so that every
-- ended subagent can be counted: `archive_state` is `taken` (the device sealed it and sends it), `complete` (the hub
-- committed the upload), `none` (no archive was taken) or `refused` (the hub refused the sealed archive for good),
-- `archive_reason` the device's reason of `none` or `refused` (one token of codes, never a path or a name),
-- `archive_unsaved` how many files of the workspace git did not hold at that export (NULL: not counted),
-- `archive_object_id` the object the state is about and `archive_at` when the hub wrote the state. All NULL for a
-- main session and for a subagent no device reported about.
--
-- Additive: the previous hub code reads and writes the table without the columns.
ALTER TABLE hub.session
    ADD COLUMN archive_state text NULL,
    ADD COLUMN archive_reason text NULL,
    ADD COLUMN archive_unsaved bigint NULL,
    ADD COLUMN archive_object_id uuid NULL,
    ADD COLUMN archive_at timestamptz NULL;
