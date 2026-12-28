-- 20261228084800_wg_hub_leads: whether the hub leads the pull requests of a workgroup, a setting of the workgroup (off without a row)
-- requires: 20261210092540_row_history
--
-- The owner's order of 2026-12-28 makes the addendum "The hub leads every pull request" of ADR-1417 a setting of each
-- workgroup instead of a feature switch of the hub, which goes with its last reader. `enabled` true: the hub
-- switches the working mode `coordinator` on for the tasks of the workgroup whose open pull requests nobody leads
-- (`agent_hub.coordinator.enrol`) and decides their pull requests as a hub that leads (`agent_hub.coordinator.store`,
-- `agent_hub.prflow`, `agent_hub.autofix`). Without a row, or with `enabled` false, every decision is the one of before
-- the addendum; a mode switched on already stays on until a person switches it off.
--
-- An admin of the organization sets it (`PUT /v1/workgroups/{wg}/hub-leads`, `agent_hub.coordinator.hubleads`);
-- switching it off keeps the row (rule E-66), and every update keeps the old values in `hub.row_history`. No row is
-- written for an existing workgroup: the default is off.

CREATE TABLE hub.wg_hub_leads (
  wg_id   uuid        PRIMARY KEY,
  org_id  uuid        NOT NULL,
  enabled boolean     NOT NULL,
  set_by  uuid        NOT NULL,
  set_at  timestamptz NOT NULL
);
CREATE INDEX wg_hub_leads_org ON hub.wg_hub_leads (org_id);
-- the workgroups with the setting on: the enrolment's gate reads them first, so a pass without any reads nothing more
CREATE INDEX wg_hub_leads_on ON hub.wg_hub_leads (wg_id) WHERE enabled;

CREATE TRIGGER wg_hub_leads_history AFTER UPDATE OR DELETE ON hub.wg_hub_leads
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('wg', 'wg_id', 'wg_id', '', '', '');

REVOKE ALL ON hub.wg_hub_leads FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.wg_hub_leads TO {writer};
