-- 20261224131500_task_mode_way_hub: the way `hub` of a working mode the hub switched on itself (hub_leads_pulls).
-- ADR-1417 and ADR-098, addenda of 2026-12-24: only the mode `coordinator` is ever switched on this way. No row changes.
ALTER TABLE hub.task_mode DROP CONSTRAINT task_mode_way_check;
ALTER TABLE hub.task_mode ADD CONSTRAINT task_mode_way_check
    CHECK (way IN ('web', 'tool', 'sentence', 'inherited', 'hub'));
