-- Settings of a PostgreSQL server that holds nothing but the databases of a test run and goes with its VM: it never
-- waits for the disk. Every test creates and drops a database of its own, and each drop makes the server write a
-- checkpoint; with the defaults the sessions of all workers stood behind those flushes, up to several seconds at once.
-- What a session sees stays the same: only a crash of the server or of its VM could lose data, and no test reads a
-- database after one. `synchronous_commit` stays as it is, because tests read which commits ask for the flush.
-- Never for a server whose data anybody keeps, and never for a run that measures times: a measurement of response times
-- starts a server of its own with the defaults (`scripts/measure_response_time.py`), and the server of the heavy runs
-- keeps them too (`scripts/measuring_setup.sh`). Both take effect with a reload.
ALTER SYSTEM SET fsync = off;
ALTER SYSTEM SET full_page_writes = off;
SELECT pg_catalog.pg_reload_conf();
