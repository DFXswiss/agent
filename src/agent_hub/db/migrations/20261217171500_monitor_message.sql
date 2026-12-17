-- 20261217171500_monitor_message: the restart prompts and dead-man messages of monitors, and the told dead-man state (ADR-1495)
-- requires: 20261212065926_monitor_turn_end
--
-- `monitor_message`: every message the hub ordered for a monitor (ADR-1495, `agent_hub.monitorops.messages`):
-- channel `session` - the one platform prompt of a restart (event `restart`) for the main session the hub placed after a
-- failed one (`session_id`); channel `orchestrator` - a plain German text the owner's hosted orchestrator is to pass on
-- to the user word for word, handed with the orchestrator's monitor notices (events `down`, `restart_failed`, `up`;
-- `test` from POST /v1/me/telegram/test, `task_id` NULL). Plaintext only: the task, the owner, the session, the event,
-- the hub's fixed text (the task's number, times and fixed words; never content, no title) and the times. `outcome`
-- (`delivered`), `outcome_at` and `outcome_by` are set once, by the device that handed it; a message is never
-- superseded and an open one is never dropped (rule E-66). At most one open test message per owner
-- (`monitor_message_test_open`).
--
-- `monitor.down_since`, `monitor.down_restart`, `monitor.down_ok_at`: the dead-man state the hub told the owner (the
-- time it told that the monitor is down, `running` or `failed` of its restart, and the monitor's `last_ok_at` at that
-- time, NULL without a successful run), so nothing repeats while unchanged, a restart of the hub changes nothing, and
-- `up` is told only for a newer successful run. Watched columns of `hub.row_history`: the trigger `monitor_history` is created again with them.
--
-- Every change is additive: the previous hub code starts on this schema and ignores the new table and columns.

CREATE TABLE hub.monitor_message (
  id         uuid        PRIMARY KEY,
  task_id    uuid        NULL,
  owner_id   uuid        NOT NULL,
  channel    text        NOT NULL CHECK (channel IN ('orchestrator', 'session')),
  event      text        NOT NULL CHECK (event IN ('down', 'restart_failed', 'up', 'test', 'restart')),
  text       text        NOT NULL CHECK (char_length(text) BETWEEN 1 AND 1024),
  session_id uuid        NULL,
  ordered_at timestamptz NOT NULL,
  outcome    text        NULL CHECK (outcome = 'delivered'),
  outcome_at timestamptz NULL,
  outcome_by uuid        NULL,
  CHECK ((outcome IS NULL) = (outcome_at IS NULL) AND (outcome IS NULL) = (outcome_by IS NULL)),
  CHECK ((channel = 'session') = (event = 'restart')),
  CHECK ((channel = 'session') = (session_id IS NOT NULL)),
  CHECK ((task_id IS NULL) = (event = 'test'))
);
CREATE INDEX monitor_message_orchestrator_open ON hub.monitor_message (owner_id, ordered_at, id)
  WHERE channel = 'orchestrator' AND outcome IS NULL;
CREATE INDEX monitor_message_session_open ON hub.monitor_message (session_id)
  WHERE channel = 'session' AND outcome IS NULL;
CREATE INDEX monitor_message_task ON hub.monitor_message (task_id, ordered_at DESC);
CREATE UNIQUE INDEX monitor_message_test_open ON hub.monitor_message (owner_id)
  WHERE event = 'test' AND outcome IS NULL;

REVOKE ALL ON hub.monitor_message FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.monitor_message TO {writer};

ALTER TABLE hub.monitor ADD COLUMN down_since timestamptz NULL;
ALTER TABLE hub.monitor ADD COLUMN down_restart text NULL CHECK (down_restart IN ('running', 'failed'));
ALTER TABLE hub.monitor ADD COLUMN down_ok_at timestamptz NULL;
ALTER TABLE hub.monitor ADD CONSTRAINT monitor_down_told
  CHECK ((down_since IS NULL) = (down_restart IS NULL) AND (down_since IS NOT NULL OR down_ok_at IS NULL));

DROP TRIGGER monitor_history ON hub.monitor;
CREATE TRIGGER monitor_history AFTER UPDATE OR DELETE ON hub.monitor
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('task', 'task_id', 'task_id', '', 'state,reason,interval_s,wakes_per_hour,daily_cost_cap_micro_usd,check_version,last_error_code,paused_by,cap_since,cost_day,cost_base_micro_usd,asked_at,asked_event,asked_session,asked_ended_at,asked_end_reason,down_since,down_restart,down_ok_at', '');
