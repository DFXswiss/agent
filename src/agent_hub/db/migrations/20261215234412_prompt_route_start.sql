-- 20261215234412_prompt_route_start: the starts of the prompt routing, stored with the event that makes them (ADR-1191)
--
-- `GET /v1/device/state` routed every prompt of every task of the device on every request (`agent_hub.sessions.prompts`):
-- about 48,000 prompts and 420 main sessions for a device with 30 tasks, 300 ms warm and seconds cold (KONZEPT E-87).
-- The routing of a main session depends on the sessions before it only through what its predecessor hands on. A main
-- session whose predecessor ended (`stopped`/`failed`) and hands it nothing is a start: the routing from it on reads
-- only its own and the later sessions and the prompts received since its creation (module docstring of
-- `agent_hub.sessions.prompts`, "Starts").
--
-- That stays true only while nothing is added before the start: no prompt event of the task received before its
-- creation and no main session of the task ordered before it. Neither is excluded by the writers (a prompt's receive
-- time is read before its transaction commits, `POST /v1/events` takes no lock of the task at all, and a main session
-- may be created outside the task's prompt lock), so each row carries what the hub had seen when it recorded it, and
-- a reader uses a row only while that still holds:
--
-- - `seq_mark`: the highest `scope_seq` of the task's prompt events in its workgroup's scope then - the only prompts the
--   routing reads, and `scope_seq` is counted per scope (a prompt event of another scope naming the task, stored before
--   #668, must not lift the mark). Events of one scope commit in the order of their `scope_seq` (the scope head row is
--   held from the number to the commit, `agent_hub.events.store`), so every such prompt event that was not visible then
--   has a higher one; a row is used only while no prompt event of the task in that scope has a higher `scope_seq` and a
--   receive time before `created_at`.
-- - `sessions_before`: the number of main sessions of the task ordered before it then; a row is used only while that
--   number is the same.
--
-- `hub.prompt_route_start` [AO]: one row per start and fingerprint (a start whose fingerprint no longer holds may be
-- recorded again with a new one), its task, its `created_at` (the order of the routing) and the hub time of the
-- record. The hub writes rows in the transaction that creates the next main session or ends its predecessor, and the
-- job `prompts.route_starts` (`agent_hub.sessions.jobs`) those of the history; a row is never changed or removed. The
-- table is derived from the sessions, transitions, audit rows and prompt events and can be built again from them; a
-- missing or unusable row only makes the routing read more.
--
-- Backfill: here the starts after a failed main session whose next session is no attempt that takes over (the first
-- transition's reason is none of `prompts.RETRY_REASONS`): such a session hands nothing on whatever its prompts were,
-- so no routing is needed to know it; with the fingerprint of this statement's snapshot. It also holds while an older
-- hub still serves during a rollout: what that hub adds later is caught by the fingerprint. One statement that inserts
-- into the new table only and reads the others (no lock that holds a writer).
--
-- hub.event: autovacuum keeps its visibility map current after a fixed number of inserted rows, as for hub.audit and
-- hub.session_transition (migration `20261214231626_insert_vacuum_routing_tables`): the routing reads a task's prompts
-- from the index alone (migration `20261215234413_prompt_route_start_index`), and a row on a page the map does not mark
-- all-visible is fetched from the table. A storage parameter only: no rewrite, a SHARE UPDATE EXCLUSIVE lock for the
-- moment of the change.

CREATE TABLE hub.prompt_route_start (
  session_id      uuid        NOT NULL,
  task_id         uuid        NOT NULL,
  created_at      timestamptz NOT NULL,
  seq_mark     bigint      NOT NULL CHECK (seq_mark >= 0),
  sessions_before integer     NOT NULL CHECK (sessions_before >= 1),
  recorded_at     timestamptz NOT NULL,
  PRIMARY KEY (session_id, seq_mark, sessions_before)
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

INSERT INTO hub.prompt_route_start (session_id, task_id, created_at, seq_mark, sessions_before, recorded_at)
SELECT f.id, f.task_id, f.created_at,
  COALESCE((SELECT max(e.scope_seq) FROM hub.event e WHERE e.task_id = f.task_id AND e.kind = 'prompt'
    AND e.scope_id = (SELECT t.wg_id FROM hub.task t WHERE t.id = f.task_id)), 0),
  (SELECT count(*) FROM hub.session b WHERE b.task_id = f.task_id AND b.depth = 0
    AND (b.created_at, b.id) < (f.created_at, f.id)),
  now()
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
