-- 20261215234412_prompt_route_start: the starts of the prompt routing, stored with the event that makes them (ADR-1191)
--
-- `GET /v1/device/state` routed every prompt of every task of the device on every request (`agent_hub.sessions.prompts`):
-- about 48,000 prompts and 420 main sessions for a device with 30 tasks, 300 ms warm and seconds cold (KONZEPT E-87).
-- The routing of a main session depends on the sessions before it only through what its predecessor hands on. A main
-- session whose predecessor ended (`stopped`/`failed`) and hands it nothing is a start: the routing from it on reads
-- only its own and the later sessions and the prompts received since its creation, and that stays true (module
-- docstring of `agent_hub.sessions.prompts`, "Starts").
--
-- `hub.prompt_route_start` [AO] holds one row per start: the main session (`session_id`), its task and its `created_at`
-- (the order of the routing), and the hub time the row was recorded. The hub writes a row in the transaction that
-- creates the next main session or ends its predecessor (`prompts.record_starts`); a row is never changed or removed,
-- because a start stays a start. The table is derived from the sessions, transitions, audit rows and prompt events: it
-- can be built again from them (`record_starts` of every task), and a missing row only makes the routing read more.
--
-- Backfill: here the starts after a failed main session whose next session is no attempt that takes over (the first
-- transition's reason is none of `prompts.RETRY_REASONS`): such a session hands nothing on whatever its prompts were,
-- so no routing is needed to know it. One statement over the main sessions, which inserts into the new table only and
-- reads the others (no lock that holds a writer). The job `prompts.route_starts` (`agent_hub.sessions.jobs`) stores the
-- other starts of the history after the start of the hub, task by task, with the routing itself.
--
-- hub.event: autovacuum keeps its visibility map current after a fixed number of inserted rows, as for hub.audit and
-- hub.session_transition (migration `20261214231626_insert_vacuum_routing_tables`): the routing reads a task's prompts
-- from the index alone (migration `20261215234413_prompt_route_start_index`), and a row on a page the map does not mark
-- all-visible is fetched from the table. A storage parameter only: no rewrite, a SHARE UPDATE EXCLUSIVE lock for the
-- moment of the change.

CREATE TABLE hub.prompt_route_start (
  session_id  uuid        PRIMARY KEY,
  task_id     uuid        NOT NULL,
  created_at  timestamptz NOT NULL,
  recorded_at timestamptz NOT NULL
);

CREATE INDEX prompt_route_start_task ON hub.prompt_route_start (task_id, created_at, session_id);

CREATE TRIGGER prompt_route_start_no_change BEFORE UPDATE OR DELETE ON hub.prompt_route_start
  FOR EACH ROW EXECUTE FUNCTION hub.refuse_change();
CREATE TRIGGER prompt_route_start_no_truncate BEFORE TRUNCATE ON hub.prompt_route_start
  FOR EACH STATEMENT EXECUTE FUNCTION hub.refuse_change();
ALTER TABLE hub.prompt_route_start ENABLE ALWAYS TRIGGER prompt_route_start_no_change;
ALTER TABLE hub.prompt_route_start ENABLE ALWAYS TRIGGER prompt_route_start_no_truncate;

REVOKE ALL ON hub.prompt_route_start FROM PUBLIC;
GRANT SELECT, INSERT ON hub.prompt_route_start TO {writer};

INSERT INTO hub.prompt_route_start (session_id, task_id, created_at, recorded_at)
SELECT f.id, f.task_id, f.created_at, now()
FROM hub.session s
JOIN LATERAL (
  SELECT n.id, n.task_id, n.created_at FROM hub.session n
  WHERE n.task_id = s.task_id AND n.depth = 0 AND (n.created_at, n.id) > (s.created_at, s.id)
  ORDER BY n.created_at, n.id LIMIT 1
) f ON true
WHERE s.depth = 0 AND s.state = 'failed'
  AND NOT COALESCE((SELECT t.reason FROM hub.session_transition t WHERE t.session_id = f.id AND t.seq = 1) = ANY (ARRAY[
    'capacity_exhausted', 'model_access_unavailable', 'device_failed', 'model_outdated', 'platform_recovery',
    'platform_branch', 'device_short', 'platform_conflict_fix'
  ]), false)
ON CONFLICT DO NOTHING;

ALTER TABLE hub.event SET (
    autovacuum_vacuum_insert_scale_factor = 0,
    autovacuum_vacuum_insert_threshold = 10000
);
