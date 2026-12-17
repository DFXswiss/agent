-- 20261217172331_quota_push_indexes: the indexes of the two reads of a quota push that scanned whole tables (ADR-1191)
-- transaction: none
--
-- A device's `quota` item (`POST /v1/device/outbox`) runs two reads that walked whole tables at the volume of
-- `tests/platform/hub/models/test_program_quota_timing.py`, together about 17 ms of a 25 ms push on a work VM:
--
-- - `credential_owner_kinds`: which device polls the owner (`agent_hub.usage.polling._ELIGIBLE_OWNERS`) joins the
--   owner's subscription credentials by owner and kind. The table's indexes by owner are all partial (`is_primary`,
--   one kind each), so the join scanned every stored credential (100,000 rows); with this index it is one probe.
-- - `session_access_unserved`: whether a live session has an order without an access (`agent_hub.models.limits`,
--   `_UNSERVED`). The hub keeps one order per session, ended sessions included (KONZEPT E-66), and almost every order
--   names an access, so the read walked every order ever kept (300,000 rows, a parallel scan) to find that none is
--   unserved. This index holds only the orders without an access.
--
-- `CREATE INDEX CONCURRENTLY` does not block the writers of the table while it reads it, and cannot run in a
-- transaction block: `agent-hub migrate` runs this file after the transaction of the other pending files, one
-- statement at a time (`agent_hub.db.migrate`). A build that was interrupted leaves an invalid index and the version
-- unrecorded; the next run drops the index and builds it again. An index holds no data of its own: dropping one
-- removes no row (KONZEPT E-66).

DROP INDEX CONCURRENTLY IF EXISTS hub.credential_owner_kinds;
CREATE INDEX CONCURRENTLY credential_owner_kinds ON hub.credential (owner_id, kind);
DROP INDEX CONCURRENTLY IF EXISTS hub.session_access_unserved;
CREATE INDEX CONCURRENTLY session_access_unserved ON hub.session_access (session_id) WHERE kind IS NULL;
