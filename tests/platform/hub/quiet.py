"""A quiet database before the timed calls of a volume test (ADR-1191 section 2: noise the routes do not cause is kept
out of the measurement, never out of the bound).

A timing test seeds hundreds of thousands to millions of rows and then measures single calls. Without this step the
server works off that seed during the measurement: its WAL checkpoints (the CI server's default `max_wal_size` fills in
seconds, logged as "checkpoints are occurring too frequently") write the seeded pages back, and autovacuum scans the
freshly seeded tables and sets their hint bits and visibility map. A call that falls into such a moment took 100 to 450
ms where its median was 7 to 12 ms (staging 0d1e59c4, run 49758868584). `quiet` does that work before the first timed
call instead: `VACUUM (ANALYZE)` of the seeded tables, a wait until no autovacuum worker runs in the test's database,
then `CHECKPOINT`. It changes no setting of the server, no bound and nothing of the measured calls.
"""

from __future__ import annotations

import time

from psycopg import sql

from tests.platform.hub import io_figures
from tests.platform.hub.conftest import HubDatabase

WAIT_SECONDS = 300.0
"""How long `quiet` waits for the autovacuum workers of the test's database to end; a worker that runs longer fails
the test with its table instead of measuring next to it."""
POLL_SECONDS = 0.2
_WORKERS = (
    "SELECT pid, query FROM pg_catalog.pg_stat_activity"
    " WHERE datname = pg_catalog.current_database() AND backend_type = 'autovacuum worker'"
)
FILLED_WITH = {"hub.pr_link": ("hub.pr_link_state",)}
"""The tables a trigger fills with each row of another one: whoever seeds the one has seeded the others."""


def quiet(database: HubDatabase, *tables: str) -> None:
    """Vacuum and analyze `tables` (qualified names such as `hub.session`) and what a trigger filled with them
    (`FILLED_WITH`), wait until no autovacuum worker runs in the test's database and write a checkpoint, all as the
    superuser of the test server (`CHECKPOINT` needs it); prints what it did and how long it took."""
    assert tables, "quiet needs the seeded tables"
    tables = tuple(dict.fromkeys(name for table in tables for name in (table, *FILLED_WITH.get(table, ()))))
    started = time.perf_counter()
    with database.admin() as admin:
        for table in tables:
            schema, name = table.split(".")
            # PARALLEL 0: a parallel vacuum of the indexes keeps its dead-row store in dynamic shared memory, which
            # does not fit the 64 MB `/dev/shm` of the CI's PostgreSQL container ("could not resize shared memory
            # segment ... No space left on device")
            admin.execute(sql.SQL("VACUUM (ANALYZE, PARALLEL 0) {}").format(sql.Identifier(schema, name)))
        vacuumed = time.perf_counter()
        deadline = vacuumed + WAIT_SECONDS
        while running := admin.execute(_WORKERS).fetchall():
            assert time.perf_counter() < deadline, f"autovacuum still runs after {WAIT_SECONDS:.0f} s: {running}"
            time.sleep(POLL_SECONDS)
        waited = time.perf_counter()
        admin.execute("CHECKPOINT")
    ended = time.perf_counter()
    print(
        f"\nquiet: VACUUM (ANALYZE) of {', '.join(tables)} {vacuumed - started:.1f} s,"
        f" autovacuum wait {waited - vacuumed:.1f} s, CHECKPOINT {ended - waited:.1f} s"
    )
    io_figures.mark()  # the measurement begins here: the WAL and I/O figures printed at the test's end count from now
