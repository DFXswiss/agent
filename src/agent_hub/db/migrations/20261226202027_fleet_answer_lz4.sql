-- 20261226202027_fleet_answer_lz4: the stored fleet answer compressed with lz4 where the server has it, so its write stays small
-- requires: 20261226085904_fleet_answer
--
-- The builder writes the whole answer of `GET /v1/platform/fleet` once a second while platform admins read it
-- (`agent_hub.platform.fleet_store.STORE_SQL`). Stored as it is (`STORAGE EXTERNAL`), the 2 to 3 MB answer of a large
-- fleet wrote 2.27 MB of write-ahead log a store, more than half the server's default WAL buffers (4 MB): the store's
-- own statement then wrote the log itself, beside whatever else wrote, and took 213.9 ms in a heavy run (ADR-1191,
-- task 01a2a672). lz4 makes the stored answer a fraction of that (a 2.06 MB answer of the fleet's shape: 82.7 KB stored,
-- 89 KB of log a store, the WAL buffers never full; uncompressed they were full 112 times in 60 stores), and it is fast
-- both ways: the database decompresses it for a hub process once per answer stored, the same bytes as before.
--
-- lz4 is an option of the server's build (`--with-lz4`); a server without it keeps the columns as they are: its
-- `default_toast_compression` offers no `lz4`. The CI checks and the marks are compressed the same way (each a few KB
-- to some ten KB, otherwise with pglz). Existing values keep their storage until the next build writes them.

DO $$
BEGIN
  IF EXISTS (SELECT 1 FROM pg_catalog.pg_settings WHERE name = 'default_toast_compression' AND 'lz4' = ANY(enumvals))
  THEN
    ALTER TABLE hub.fleet_answer
      ALTER COLUMN overview SET STORAGE EXTENDED,
      ALTER COLUMN overview SET COMPRESSION lz4,
      ALTER COLUMN checks SET COMPRESSION lz4,
      ALTER COLUMN marks SET COMPRESSION lz4;
  END IF;
END
$$;
