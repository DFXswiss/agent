-- 20270101120600_session_terminal_hold: a terminal keeps its task open before it is paired
-- requires: 20261231220900_session_rest
--
-- ADR-4681 section 8. `terminal_attaches`: the number of the newest terminal the session's device joined a tunnel for
-- (`agent_hub.terminal.routes`), written before the tunnel is paired. `rest_attaches`: how many terminals the newest
-- report of the session at rest covers (`session.rest`, `agent_hub.contexts.outbox`). While the first is greater, or
-- the report names none, the hub closes no task on it (`agent_hub.tasks.pending`). NULL: no terminal, and a report of a
-- runner that does not count them.
--
-- Additive: the previous hub code reads and writes the table without the columns.
ALTER TABLE hub.session
    ADD COLUMN terminal_attaches integer NULL,
    ADD COLUMN rest_attaches integer NULL;
