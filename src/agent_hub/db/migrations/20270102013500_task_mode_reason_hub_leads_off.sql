-- 20270102013500_task_mode_reason_hub_leads_off: the reason hub_leads_off of a mode the hub switched off with the setting of its workgroup.
-- requires: 0057_task_modes
-- ADR-1417, addendum "The way back": `agent_hub.coordinator.withdraw` ends the modes the hub switched on (way `hub`) once
-- the setting `hub.wg_hub_leads` of their workgroup is off. No row changes.
ALTER TABLE hub.task_mode DROP CONSTRAINT task_mode_reason_check;
ALTER TABLE hub.task_mode ADD CONSTRAINT task_mode_reason_check
    CHECK (reason IN ('person', 'session', 'chooser_left', 'hub_leads_off'));
