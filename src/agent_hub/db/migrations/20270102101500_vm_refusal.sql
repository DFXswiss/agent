-- 20270102101500_vm_refusal: the VM starts a device refused, with the figures it measured (ADR-5880)
--
-- `hub.vm_refusal`: one row per start of a session whose VM the device could not hold (`agent_hub.scheduler.refusals`).
-- `resource` is what was short, `need_mib` what the VM needs, `free_mib` what the device measured, `reported_mib` the
-- figure of the device's last report the hub had placed by (NULL: it reports none), and `changed_at` when that figure
-- changed. While it is NULL the hub orders no VM of that need or more on the device. It is set once; no row is deleted
-- (E-66), and the writer holds no DELETE. No foreign key, like `context_start_failure`, so the migration locks no table
-- in use. No column carries content.

CREATE TABLE hub.vm_refusal (
  session_id   uuid        PRIMARY KEY,
  device_id    uuid        NOT NULL,
  resource     text        NOT NULL CHECK (resource IN ('memory', 'turn', 'disk')),
  need_mib     bigint      NOT NULL CHECK (need_mib > 0),
  free_mib     bigint      NOT NULL CHECK (free_mib >= 0),
  reported_mib bigint      CHECK (reported_mib >= 0),
  refused_at   timestamptz NOT NULL,
  changed_at   timestamptz,
  CHECK (changed_at IS NOT NULL OR reported_mib IS NOT NULL)
);

CREATE INDEX vm_refusal_open ON hub.vm_refusal (device_id) WHERE changed_at IS NULL;
CREATE INDEX vm_refusal_device ON hub.vm_refusal (device_id, refused_at DESC, session_id DESC);

REVOKE ALL ON hub.vm_refusal FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.vm_refusal TO {writer};
