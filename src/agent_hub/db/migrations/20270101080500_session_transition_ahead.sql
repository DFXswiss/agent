-- 20270101080500_session_transition_ahead: a step of a start that reached the hub ahead of its device's outbox (ADR-048)
--
-- A device sends the steps of a session's start (`vm_assigning`, `vm_ready`) at once, also while older reports of it
-- wait in its outbox (`POST /v1/device/outbox` with `ahead`, `agent_hub.outbox.ahead`). Such a step is on time however
-- late the device's other reports are, so what the hub reads of a device's delay (`agent_hub.failover.watchdog.LAG_SQL`)
-- leaves it out.
--
-- Additive: a constant default, so no row is rewritten; the previous hub code neither reads nor writes the column.

ALTER TABLE hub.session_transition ADD COLUMN ahead boolean NOT NULL DEFAULT false;
