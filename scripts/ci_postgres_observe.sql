-- Observability of the throwaway PostgreSQL service of the CI jobs, nothing else: the server records the time of its
-- reads, writes and fsyncs (`track_io_timing`) and of its WAL writes and WAL fsyncs (`track_wal_io_timing`), logs a
-- lock wait longer than `deadlock_timeout` (`log_lock_waits`) and every statement of 50 ms or more
-- (`log_min_duration_statement`). The service's log is printed at the end of the job; the timing tests print the
-- figures of `pg_stat_wal`, `pg_stat_io` and the checkpointer of their measurement (`tests/platform/hub/io_figures.py`).
-- No option here changes what is durable or when a commit returns (fsync, synchronous_commit, full_page_writes and
-- wal_level stay as the image sets them). All four take effect with a reload, without a restart of the service.
ALTER SYSTEM SET track_io_timing = on;
ALTER SYSTEM SET track_wal_io_timing = on;
ALTER SYSTEM SET log_lock_waits = on;
ALTER SYSTEM SET log_min_duration_statement = '50ms';
SELECT pg_catalog.pg_reload_conf();
