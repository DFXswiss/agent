"""The migrations of the runner's store, in the order they run (by their ID)."""

from stores.series import Migration

SERIES = (
    Migration(
        "20261220080000_test_run",
        "CREATE TABLE test_run (id text PRIMARY KEY, task text NOT NULL)",
    ),
    Migration(
        "20261224093107_test_run_files",
        "CREATE TABLE test_run_files (run text PRIMARY KEY REFERENCES test_run (id), bytes integer NOT NULL)",
        requires="20261224091500_test_run_state",
    ),
    Migration(
        "20261224091500_test_run_state",
        "ALTER TABLE test_run ADD COLUMN state text NOT NULL DEFAULT 'started'",
        requires="20261220080000_test_run",
    ),
    Migration(
        "20261224101000_test_run_files_expiry",
        "ALTER TABLE test_run_files ADD COLUMN expires_at text",
        requires="20261224093107_test_run_files",
    ),
)
