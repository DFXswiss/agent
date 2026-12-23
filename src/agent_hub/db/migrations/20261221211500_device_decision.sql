-- 20261221211500_device_decision: the former device settings, decided by the hub (ADR-820, work package WP-00)
-- requires: 20261221135740_merge_operation
--
-- Rule E-76 (ADR-820): a device decides nothing the hub can decide. The settings a device read from its own
-- `runner.env` (the size of its session-VM pool, the idle and queue times, the warm pools, the largest work VM, the
-- checkpoint limits, the log bound, the live picture and the search of the browser, operator root in the guests) are
-- rows here and reach the device in the field `decisions` of `GET /v1/device/state` (`agent_hub.device.decisions`).
-- One row per field and scope: the platform default (no device, no kind), a default of one device kind, and the
-- override of one device; the most specific row with a value wins. A row is never deleted (rule E-66): an override is
-- withdrawn by setting its value to NULL. The seeded platform defaults are the defaults the runner held in its code
-- until this change, so no device changes its behaviour with it; operator root in the guests stays `on` on platform
-- devices and `off` on the devices of an organization, as the device kind decided it before.

CREATE TABLE hub.device_decision (
  id          uuid        PRIMARY KEY,
  device_id   uuid        NULL REFERENCES hub.device (id),
  device_kind text        NULL CHECK (device_kind IN ('platform', 'org')),
  field       text        NOT NULL CHECK (field ~ '^[a-z][a-z0-9_]{{0,31}}(\.[a-z][a-z0-9_]{{0,31}})?$'),
  value       jsonb       NULL CHECK (value IS NULL OR jsonb_typeof(value) IN ('number', 'string', 'boolean')),
  updated_at  timestamptz NOT NULL,
  updated_by  uuid        NULL,
  CHECK (device_id IS NULL OR device_kind IS NULL)
);
CREATE UNIQUE INDEX device_decision_platform ON hub.device_decision (field)
  WHERE device_id IS NULL AND device_kind IS NULL;
CREATE UNIQUE INDEX device_decision_kind ON hub.device_decision (device_kind, field) WHERE device_kind IS NOT NULL;
CREATE UNIQUE INDEX device_decision_device ON hub.device_decision (device_id, field) WHERE device_id IS NOT NULL;

-- the time of the seed is the migration's own, not the moment it ran, so every history of the migrations gives the
-- same rows (tests/platform/migrations/test_order.py)
INSERT INTO hub.device_decision (id, device_id, device_kind, field, value, updated_at) VALUES
  ('01a29a70-0000-7000-8000-000000000001', NULL, NULL, 'vm_size.cpus', '4', TIMESTAMPTZ '2026-12-21 21:15:00+00'),
  ('01a29a70-0000-7000-8000-000000000002', NULL, NULL, 'idle.session_s', '1800', TIMESTAMPTZ '2026-12-21 21:15:00+00'),
  ('01a29a70-0000-7000-8000-000000000003', NULL, NULL, 'idle.vm_s', '1800', TIMESTAMPTZ '2026-12-21 21:15:00+00'),
  ('01a29a70-0000-7000-8000-000000000004', NULL, NULL, 'idle.workvm_s', '600', TIMESTAMPTZ '2026-12-21 21:15:00+00'),
  ('01a29a70-0000-7000-8000-000000000005', NULL, NULL, 'idle.workvm_keep_stopped_s', '86400', TIMESTAMPTZ '2026-12-21 21:15:00+00'),
  ('01a29a70-0000-7000-8000-000000000006', NULL, NULL, 'idle.browser_s', '600', TIMESTAMPTZ '2026-12-21 21:15:00+00'),
  ('01a29a70-0000-7000-8000-000000000007', NULL, NULL, 'idle.mac_s', '3600', TIMESTAMPTZ '2026-12-21 21:15:00+00'),
  ('01a29a70-0000-7000-8000-000000000008', NULL, NULL, 'idle.mac_lost_s', '300', TIMESTAMPTZ '2026-12-21 21:15:00+00'),
  ('01a29a70-0000-7000-8000-000000000009', NULL, NULL, 'queue.workvm_s', '900', TIMESTAMPTZ '2026-12-21 21:15:00+00'),
  ('01a29a70-0000-7000-8000-00000000000a', NULL, NULL, 'queue.mac_s', '3600', TIMESTAMPTZ '2026-12-21 21:15:00+00'),
  ('01a29a70-0000-7000-8000-00000000000b', NULL, NULL, 'pool.session', '1', TIMESTAMPTZ '2026-12-21 21:15:00+00'),
  ('01a29a70-0000-7000-8000-00000000000c', NULL, NULL, 'pool.workvm', '1', TIMESTAMPTZ '2026-12-21 21:15:00+00'),
  ('01a29a70-0000-7000-8000-00000000000d', NULL, NULL, 'workvm.max_size', '8', TIMESTAMPTZ '2026-12-21 21:15:00+00'),
  ('01a29a70-0000-7000-8000-00000000000e', NULL, NULL, 'context.interval_s', '600', TIMESTAMPTZ '2026-12-21 21:15:00+00'),
  ('01a29a70-0000-7000-8000-00000000000f', NULL, NULL, 'context.workspace_mib', '4096', TIMESTAMPTZ '2026-12-21 21:15:00+00'),
  ('01a29a70-0000-7000-8000-000000000010', NULL, NULL, 'context.transcript_mib', '4096', TIMESTAMPTZ '2026-12-21 21:15:00+00'),
  ('01a29a70-0000-7000-8000-000000000011', NULL, NULL, 'context.wait_s', '180', TIMESTAMPTZ '2026-12-21 21:15:00+00'),
  ('01a29a70-0000-7000-8000-000000000012', NULL, NULL, 'log_max_mib', '256', TIMESTAMPTZ '2026-12-21 21:15:00+00'),
  ('01a29a70-0000-7000-8000-000000000013', NULL, NULL, 'browser.live_max_kbps', '3000', TIMESTAMPTZ '2026-12-21 21:15:00+00'),
  ('01a29a70-0000-7000-8000-000000000014', NULL, NULL, 'browser.search_url', '""', TIMESTAMPTZ '2026-12-21 21:15:00+00'),
  ('01a29a70-0000-7000-8000-000000000015', NULL, 'platform', 'guest_operator_root', 'true', TIMESTAMPTZ '2026-12-21 21:15:00+00'),
  ('01a29a70-0000-7000-8000-000000000016', NULL, 'org', 'guest_operator_root', 'false', TIMESTAMPTZ '2026-12-21 21:15:00+00');

-- rule E-66: every overwritten value is kept (`agent_hub.storage.history`); a platform or kind default has no device
-- and is kept as `none` (no export selects it). Updates only: the writer may not delete a row (no grant below), and
-- the one delete there is - the restore of a backup replacing the seeded defaults by the exported ones
-- (`agent_hub.backup.restore.insert`, `TableRule.seeded`) - is no change of a decision and keeps nothing.
CREATE TRIGGER device_decision_history AFTER UPDATE ON hub.device_decision
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('device', 'device_id', 'id', '', 'value', '');

REVOKE ALL ON hub.device_decision FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.device_decision TO {writer};

-- The carry of a former explicit `GUEST_OPERATOR_ROOT` (`agent_hub.device.decisions.ask_carry`, `carry_pass`;
-- ADR-1191 section 4, "accept and return"): the device's outbox push writes one row per device with the reported value
-- (`on` true, `off` false) and nothing else, the job `device.decision_carry` writes the override with its audit row
-- outside the request where the value differs from the device kind's default, and closes the row. One row per device,
-- never deleted: a device asks once, a later report finds its row.
CREATE TABLE hub.device_decision_carry (
  device_id    uuid        PRIMARY KEY REFERENCES hub.device (id),
  value        boolean     NOT NULL,
  requested_at timestamptz NOT NULL,
  decided_at   timestamptz NULL
);
CREATE INDEX device_decision_carry_open ON hub.device_decision_carry (requested_at) WHERE decided_at IS NULL;

REVOKE ALL ON hub.device_decision_carry FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.device_decision_carry TO {writer};
