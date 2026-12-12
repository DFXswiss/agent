-- 20261211195311_monitor_notice: the notices of monitors to their owner's hosted orchestrator and the time it last prompted a monitor (ADR-940 P3)
-- requires: 20261211141501_monitor
--
-- `monitor_notice`: every notice the hub ordered for the owner of a monitor's task, to be handed to the owner's hosted
-- orchestrator as a prompt of the platform (ADR-940 section 7, `agent_hub.monitorops.notices`): a brake (`degraded`,
-- `wake_cap`, `cost_cap`), `stale`, `recovered`, or the end of a turn of the monitor's main session that a monitor wake
-- or the orchestrator's own prompt started (`turn_end`). Plaintext only: the task, the owner, the event and the times;
-- never content. `delivered_at` and `delivered_by` are set once, by the device that served the orchestrator's session;
-- a notice that waits is never dropped (rule E-66).
--
-- `monitor.asked_at`: when the agent of the owner's hosted orchestrator session last wrote a prompt to the monitor's
-- task; the end of the turn it started is told back (`turn_end`). Kept in `hub.row_history` with the monitor's other
-- watched columns: the trigger `monitor_history` is created again with it.
--
-- Every change is additive: the previous hub code starts on this schema and ignores the new table and column.

CREATE TABLE hub.monitor_notice (
  id           uuid        PRIMARY KEY,
  task_id      uuid        NOT NULL,
  owner_id     uuid        NOT NULL,
  event        text        NOT NULL CHECK (event IN ('degraded', 'stale', 'wake_cap', 'cost_cap', 'recovered', 'turn_end')),
  ordered_at   timestamptz NOT NULL,
  delivered_at timestamptz NULL,
  delivered_by uuid        NULL,
  CHECK ((delivered_at IS NULL) = (delivered_by IS NULL))
);
CREATE INDEX monitor_notice_open ON hub.monitor_notice (owner_id, ordered_at) WHERE delivered_at IS NULL;
CREATE INDEX monitor_notice_task ON hub.monitor_notice (task_id, event, ordered_at DESC);

REVOKE ALL ON hub.monitor_notice FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.monitor_notice TO {writer};

ALTER TABLE hub.monitor ADD COLUMN asked_at timestamptz NULL;

DROP TRIGGER monitor_history ON hub.monitor;
CREATE TRIGGER monitor_history AFTER UPDATE OR DELETE ON hub.monitor
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('task', 'task_id', 'task_id', '', 'state,reason,interval_s,wakes_per_hour,daily_cost_cap_micro_usd,check_version,last_error_code,paused_by,cap_since,cost_day,cost_base_micro_usd,asked_at', '');
