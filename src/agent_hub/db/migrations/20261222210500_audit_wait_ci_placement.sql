-- 20261222210500_audit_wait_ci_placement: the write log rows of the five routes of a placed CI check wait for their place in the audit chain
-- requires: 20261221113000_audit_wait_head_read
-- requires: 20261222190103_ci_placement
-- requires: 20261222201830_launcher_orders
--
-- ML-20 (ADR-2020 D-2020-14), ADR-1191, the owner's rule that every request answers within 100 ms: the routes of
-- `agent_hub.ciplace` (`POST /v1/device/ci-placements`, `/room`, `/poll`, `/cancel`, `/report`) are audited by the
-- request pipeline's generic row (`agent_hub.audit.generic_routes`). Their first write log row of a key (`request.write`,
-- or `request.refused` of a refused request) takes the way of 20261221090500_audit_wait_writes
-- (`agent_hub.audit.readwait.deferrable_write`): while another transaction holds the global audit lock it is stored in
-- `hub.audit_read_wait` instead of waiting for the lock, and a pass of the read log's sweeper appends it later. These
-- routes write no row of their own (their record is `hub.ci_placement`), so only the write log clause widens: exactly
-- the method `POST` with one of these five route templates.
-- The check replaces the one of 20261222201830_launcher_orders and keeps everything that one admits (the action
-- `device.launcher_order`, the two `PUT` routes and the two `POST` routes of the launcher), so the new check is the union
-- of both widenings. The clause is required to be TRUE (`IS TRUE`), as in 20261221113000_audit_wait_head_read.
-- Additive: the check only widens, added NOT VALID like before; a previous hub neither writes nor reads such a row, so
-- after a rollback such a row waits for a release that knows it.

ALTER TABLE hub.audit_read_wait DROP CONSTRAINT audit_read_wait_action_check;
ALTER TABLE hub.audit_read_wait ADD CONSTRAINT audit_read_wait_action_check
  CHECK (
    action LIKE 'read.%'
    OR action IN ('audit.repeat', 'org.pull_overview', 'github.head_read_installation', 'device.launcher_order')
    OR (
      action IN ('request.write', 'request.refused')
      AND (
        (detail->>'method' = 'PUT'
          AND detail->>'route' IN ('/v1/orgs/{org}/pull-overview', '/v1/github-identities/{id}/head-read-installation'))
        OR (detail->>'method' = 'POST'
          AND detail->>'route' IN ('/v1/device/launcher/orders/{id}/result', '/v1/device/launcher/report'))
        OR (
          detail->>'method' = 'POST'
          AND detail->>'route' IN (
            '/v1/device/ci-placements',
            '/v1/device/ci-placements/room',
            '/v1/device/ci-placements/poll',
            '/v1/device/ci-placements/cancel',
            '/v1/device/ci-placements/report'
          )
        )
      )
    ) IS TRUE
  ) NOT VALID;
