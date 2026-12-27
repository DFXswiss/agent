"""Reading scattered rows of a table ahead (ADR-1191).

The rows of one owner lie scattered over a table that all owners share, so on a cold cache, right after a restart of the
database for example, each is one random read. An index scan waits for one after the other: 250 rows of a task's audit
took up to 158 ms and 2,000 devices of a person up to 625 ms. A bitmap scan names its reads to the system ahead
(`effective_io_concurrency`), so they wait together. `ON` holds the planner to it for the statements up to `OFF`; both
end with the transaction.
"""

from __future__ import annotations

ON = "SET LOCAL enable_indexscan = off; SET LOCAL enable_seqscan = off; SET LOCAL effective_io_concurrency = 64"
OFF = (
    "SET LOCAL enable_indexscan TO DEFAULT; SET LOCAL enable_seqscan TO DEFAULT;"
    " SET LOCAL effective_io_concurrency TO DEFAULT"
)
