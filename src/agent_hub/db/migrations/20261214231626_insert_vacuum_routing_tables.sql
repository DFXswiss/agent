-- 20261214231626_insert_vacuum_routing_tables: autovacuum keeps the visibility map of hub.audit and hub.session_transition current after a fixed number of inserted rows
--
-- The routing (`agent_hub.sessions.prompts.MAIN_SESSIONS_SQL`) reads a session's `working` transitions, the reason of
-- its first transition and its refusals from the indexes alone (migration `20261214164819_routing_indexes`); a row on a
-- page the visibility map does not mark all-visible is fetched from the table as well. Both tables only receive inserts,
-- and with the server default (`autovacuum_vacuum_insert_scale_factor` 0.2) an insert-triggered vacuum, which sets the
-- visibility map, started only after a fifth of the table was new: about 1.1 million transitions or 2.4 million audit
-- rows at the size of the measurement of 2026-12-14. The newest rows - those of the sessions that work, which a device
-- routes on every request - stayed off the map that long. A fixed threshold of 10,000 inserted rows instead keeps the
-- unvacuumed tail of each table at about 10,000 rows (plus what arrives during the autovacuum naptime); such a vacuum
-- reads only the pages changed since the last one (the visibility map skips the rest) and finds no dead rows to clean.
-- The settings are storage parameters only: no rewrite, a SHARE UPDATE EXCLUSIVE lock for the moment of the change,
-- which blocks no read and no write of the table (ADR-111 addendum 2026-12-14 on the visibility map, runbook
-- hub-storage section 7).

ALTER TABLE hub.session_transition SET (
    autovacuum_vacuum_insert_scale_factor = 0,
    autovacuum_vacuum_insert_threshold = 10000
);

ALTER TABLE hub.audit SET (
    autovacuum_vacuum_insert_scale_factor = 0,
    autovacuum_vacuum_insert_threshold = 10000
);
