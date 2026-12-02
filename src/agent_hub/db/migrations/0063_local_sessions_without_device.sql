-- 0063_local_sessions_without_device: a local session runs on no device (ADR-308 second revision; 02-data-model.md
-- section 2.4).
--
-- The starter's computer is no device any more: the starter's paired agent (the agent tool's `local bridge`) reports
-- the session (`POST /v1/sessions/<session>/local`) and writes its text log. `local_seen_at` is the hub's time of its
-- last call (a live local session without one for 10 minutes fails with `local_unreachable`, job
-- `localsessions.unreachable`); `local_control` keeps a `stop` or `interrupt` of `POST /v1/sessions/<session>/control`
-- until the next call, which answers and clears it.
--
-- The local sessions of the first version ran on a device (the owner's Mac enrolled as an org device, its runner
-- adopted them). Those still live end `stopped` here with a transition of the hub: no runner follows them any more.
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
