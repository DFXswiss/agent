-- 0061_device_pull_epochs: a newly assigned device does not replay the event history it can never open (03-api.md
-- section 6.1 `GET /v1/device/pull`, 05-runner.md section 2.3; 02-data-model.md sections 2.1 and 3).
--
-- `event_scope_epoch` lets the device pull find the first event of a scope sealed with an epoch the device held
-- (`agent_hub.events.read.first_seq`: one probe per epoch) instead of walking every event of the older epochs along
-- the primary key `(scope_id, scope_seq)`.
--
-- `device_presence.inbox_drained` names the scopes the device's last pull drained (no matching event left after the
-- returned ones); NULL until the device pulls after a connect. The scheduler prefers a device that is not catching up
-- on the workgroup's scope (`agent_hub.scheduler.load`).

CREATE INDEX event_scope_epoch ON hub.event (scope_id, epoch, scope_seq);

ALTER TABLE hub.device_presence ADD COLUMN inbox_drained uuid[] NULL;
