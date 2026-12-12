-- 20261212145433_host_bridge_apps: the laptop bridge carries host.applescript and host.browser.*, and the notification host.waiting tells the owner that a session waits for the laptop (ADR-904 stage S4b)
-- requires: 20261212134333_host_bridge_history_polls
-- requires: 20261211141501_monitor
--
-- `hub.host_request.type` takes the new operation types; `hub.notification.kind` takes `host.waiting`, a task-level
-- notification to the task owner while a session waits for the owner's laptop bridge with `wait_seconds`
-- (`agent_hub.hostbridge.service.admit`). Both checks are replaced NOT VALID like every earlier change of a kind list:
-- every existing row has an old value; the kind list keeps `monitor.alert` of 20261211141501_monitor (ADR-940).
-- Additive: the previous hub code starts on this schema.

ALTER TABLE hub.host_request DROP CONSTRAINT host_request_type_check;
ALTER TABLE hub.host_request ADD CONSTRAINT host_request_type_check CHECK (type IN (
  'host.exec', 'host.file', 'host.applescript', 'host.browser.navigate', 'host.browser.snapshot', 'host.browser.click',
  'host.browser.type', 'host.browser.evaluate', 'host.browser.screenshot'))
  NOT VALID;

ALTER TABLE hub.notification DROP CONSTRAINT notification_kind_check;
ALTER TABLE hub.notification ADD CONSTRAINT notification_kind_check CHECK (kind IN (
  'whiteboard.entry', 'task.idle', 'task.failed', 'task.attention', 'invite.accepted', 'rotation.required',
  'agent.account_change', 'org.admitted', 'operator.request', 'device.needed', 'model.switched',
  'prompt.waiting_for_device', 'support.release', 'support.access', 'support.people', 'subscription.attention', 'task.reply',
  'skills.failed', 'monitor.alert', 'host.waiting'))
  NOT VALID;
