-- 20261221181125_task_mode_turns: The turn rules the hub sends with a working mode it drives (ADR-1417 addendum of 2026-12-21): the device carries them out.
--
-- `turns` keeps the field `turns` of the mode's entry in the section `task_modes` of the last desired state
-- (`agent_hub.coordinator.turns`): null for a mode whose turns the hub does not give (every mode before this change,
-- and an older hub, which sends no such field), else `{answer_turn_end, quiet_operations, wake_on_stopped_child}`, which
-- the turn-end guard (`github.moved_target`) and the wake (`pings.wake`, `pings.note`) carry out.
ALTER TABLE runner.task_mode ADD COLUMN turns jsonb;
