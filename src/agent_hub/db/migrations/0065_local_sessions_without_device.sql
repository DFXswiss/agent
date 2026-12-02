-- 0065_local_sessions_without_device: a local session runs on no device (ADR-308 second revision; 02-data-model.md
-- section 2.4).
--
-- The starter's computer is no device any more: the starter's paired agent (the agent tool's `local bridge`) reports
-- the session (`POST /v1/sessions/<session>/local`) and writes its text log. `local_seen_at` is the hub's time of its
-- last call (a live local session without one for 10 minutes fails with `local_unreachable`, job
-- `localsessions.unreachable`); `local_control` keeps a `stop` or `interrupt` of `POST /v1/sessions/<session>/control`
-- until the next call, which answers and clears it.
--
-- The local sessions of the first version ran on a device (the owner's Mac enrolled as an org device, its runner
-- adopted them). Those still live end `stopped` here with a transition of the hub: no runner follows them any more,
-- and their tasks become `idle` when nothing else works in them.
-- Their tmux sessions stay on the Mac; the new `agent-platform local start` begins new ones.

ALTER TABLE hub.session ADD COLUMN local_seen_at timestamptz NULL;
ALTER TABLE hub.session ADD COLUMN local_control text NULL CHECK (local_control IN ('interrupt', 'stop'));

INSERT INTO hub.session_transition (session_id, seq, state, reason, at, received_at, reported_by)
SELECT s.id, (SELECT COALESCE(MAX(t.seq), 0) + 1 FROM hub.session_transition t WHERE t.session_id = s.id), 'stopped',
       NULL, now(), now(), NULL
  FROM hub.session s
 WHERE s.local_session AND s.device_id IS NOT NULL AND s.state NOT IN ('stopped', 'failed');

UPDATE hub.session SET state = 'stopped', state_reason = NULL, ended_at = now()
 WHERE local_session AND device_id IS NOT NULL AND state NOT IN ('stopped', 'failed');

-- Their tasks: a task whose newest main session is such an ended local session and in which nothing else works is
-- `idle`, as the hub derives it (`agent_hub.sessions.derive.task_state`), with a transition of the hub.
INSERT INTO hub.task_transition (task_id, seq, state, reason, at, by_id)
SELECT t.id, (SELECT COALESCE(MAX(x.seq), 0) + 1 FROM hub.task_transition x WHERE x.task_id = t.id), 'idle', NULL,
       now(), NULL
  FROM hub.task t
 WHERE t.state NOT IN ('idle', 'closed')
   AND EXISTS (SELECT 1 FROM hub.session m
                WHERE m.id = (SELECT n.id FROM hub.session n WHERE n.task_id = t.id AND n.depth = 0
                               ORDER BY n.created_at DESC, n.id DESC LIMIT 1)
                  AND m.local_session AND m.device_id IS NOT NULL AND m.state = 'stopped')
   AND NOT EXISTS (SELECT 1 FROM hub.session w WHERE w.task_id = t.id AND w.state = 'working');

UPDATE hub.task t SET state = 'idle', state_reason = NULL, state_at = now()
 WHERE t.state NOT IN ('idle', 'closed')
   AND EXISTS (SELECT 1 FROM hub.session m
                WHERE m.id = (SELECT n.id FROM hub.session n WHERE n.task_id = t.id AND n.depth = 0
                               ORDER BY n.created_at DESC, n.id DESC LIMIT 1)
                  AND m.local_session AND m.device_id IS NOT NULL AND m.state = 'stopped')
   AND NOT EXISTS (SELECT 1 FROM hub.session w WHERE w.task_id = t.id AND w.state = 'working');
