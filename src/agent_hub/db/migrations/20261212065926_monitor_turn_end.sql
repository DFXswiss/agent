-- 20261212065926_monitor_turn_end: the end of the turn a monitor wake or the orchestrator's prompt started, as the device reports it (ADR-940 P3)
-- requires: 20261211195311_monitor_notice
--
-- The notice `turn_end` tells the owner's hosted orchestrator the end of exactly the turn a monitor wake or the
-- orchestrator's own prompt started (ADR-940 section 7). The hub never sees which prompt a turn of the guest started,
-- so the device that serves the task's main session reports that end (the device route `.../monitor/turns/<ref>`,
-- `agent_hub.monitorops.notices.turn_reported`): a prompt that waited behind another one is told at the end of its own
-- turn, never at the end of the other.
--
-- `monitor_wake.turn_ended_at`: the hub's time of the device's report that the turn the wake's prompt started ended;
-- set once.
-- `monitor.asked_event`: the newest prompt (its event ID) the agent of the owner's hosted orchestrator session wrote to
-- the monitor's task (`asked_at` its time); `monitor.asked_ended_at`: the hub's time of the device's report that the
-- turn that prompt started ended, NULL again with the next such prompt. Both are watched columns of `hub.row_history`:
-- the trigger `monitor_history` is created again with them.
--
-- Every change is additive: the previous hub code starts on this schema and ignores the new columns.

ALTER TABLE hub.monitor_wake ADD COLUMN turn_ended_at timestamptz NULL;
ALTER TABLE hub.monitor ADD COLUMN asked_event uuid NULL;
ALTER TABLE hub.monitor ADD COLUMN asked_ended_at timestamptz NULL;

DROP TRIGGER monitor_history ON hub.monitor;
CREATE TRIGGER monitor_history AFTER UPDATE OR DELETE ON hub.monitor
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('task', 'task_id', 'task_id', '', 'state,reason,interval_s,wakes_per_hour,daily_cost_cap_micro_usd,check_version,last_error_code,paused_by,cap_since,cost_day,cost_base_micro_usd,asked_at,asked_event,asked_ended_at', '');
