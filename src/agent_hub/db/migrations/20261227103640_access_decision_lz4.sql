-- 20261227103640_access_decision_lz4: the candidates of a logged decision compressed with lz4 where the server has it
-- requires: 20261210100509_access_decisions
--
-- Every model access decision writes its candidates to `hub.access_decision` inside the request that starts the session
-- (`agent_hub.models.access.record`): 255 KB of JSON at a thousand candidates. pglz, the server's default, took a third of
-- the insert: 4.9 ms with it and 3.3 ms with lz4 (median of 60 inserts, PostgreSQL 16, one core), for the same 77 KB
-- stored. The value read back is the same.
--
-- lz4 is an option of the server's build (`--with-lz4`); a server without it keeps the column as it is: its
-- `default_toast_compression` offers no `lz4` (as migration 20261226202027_fleet_answer_lz4). Rows written before keep
-- their storage; the statement changes the catalog alone and rewrites no row.

DO $$
BEGIN
  IF EXISTS (SELECT 1 FROM pg_catalog.pg_settings WHERE name = 'default_toast_compression' AND 'lz4' = ANY(enumvals))
  THEN
    ALTER TABLE hub.access_decision ALTER COLUMN candidates SET COMPRESSION lz4;
  END IF;
END
$$;
