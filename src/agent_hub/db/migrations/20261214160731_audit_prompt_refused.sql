-- 20261214160731_audit_prompt_refused: a partial index of the refusals of hub.audit, built concurrently
-- transaction: none
--
-- The routing of the prompts (`agent_hub.sessions.prompts.main_sessions`) reads the refusals of every main session of
-- the tasks it routes (`session.prompt_refused`, a step that consumes a prompt). Through `audit_session` (session_id,
-- seq) it read every audit row of each session from the table and kept the few refusals: with millions of audit rows
-- one request of a device's state took seconds and eight of them held the whole pool of the hub (2026-12-14). This
-- index holds only the refusals, so each session costs one probe of a small index.
--
-- `CREATE INDEX CONCURRENTLY` does not block the writers of hub.audit while it reads the table, and cannot run in a
-- transaction block: `agent-hub migrate` runs this file after the transaction of the other pending files, one
-- statement at a time (`agent_hub.db.migrate.outside_transaction`). A build that was interrupted leaves an invalid
-- index of this name and the version unrecorded; the next run drops that index and builds it again. The index holds
-- no data of its own: dropping it removes no audit row (KONZEPT E-66).

DROP INDEX CONCURRENTLY IF EXISTS hub.audit_prompt_refused;

CREATE INDEX CONCURRENTLY audit_prompt_refused ON hub.audit (session_id, at)
  WHERE action = 'session.prompt_refused';
