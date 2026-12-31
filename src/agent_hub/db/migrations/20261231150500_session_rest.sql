-- 20261231150500_session_rest: what a device proved about a main session at rest
-- requires: 0001_init
--
-- ADR-4681 section 8, outbox audit `session.rest` (`agent_hub.contexts.outbox`): the newest report about the session,
-- `rest_seq` the transition it is bound to, `rest_workspace` (`git`, `git_unsaved`, `unknown`) whether git holds every
-- file of it, `rest_terminal` whether a terminal was attached, `rest_at` when the hub received it. A report before the
-- session's newest `working` says nothing about its present rest (`agent_hub.tasks.pending`). NULL while no report came.
--
-- Additive: the previous hub code reads and writes the table without the columns.
ALTER TABLE hub.session
    ADD COLUMN rest_seq integer NULL,
    ADD COLUMN rest_workspace text NULL,
    ADD COLUMN rest_terminal boolean NULL,
    ADD COLUMN rest_at timestamptz NULL;
