-- 20261212145433_host_bridge_apps: the laptop bridge carries host.applescript and host.browser.*, and the notification host.waiting tells the owner that a session waits for the laptop (ADR-904 stage S4b)
-- requires: 20261212134333_host_bridge_history_polls
-- requires: 20261211141501_monitor
-- requires: 20261211180947_work_watchers
--
-- `hub.host_request.type` takes the new operation types; `hub.notification.kind` takes `host.waiting`, a task-level
-- notification to the task owner while a session waits for the owner's laptop bridge with `wait_seconds`
-- (`agent_hub.hostbridge.service.admit`). Both checks are replaced NOT VALID like every earlier change of a kind list:
-- every existing row has an old value. The kind list is not written out: like 20261211180947_work_watchers, this
-- migration reads the kinds the check admits in the database it runs on and adds `host.waiting` to them, so every kind
-- another migration admitted before it (`monitor.alert` of 20261211141501_monitor, the kinds of work management of
-- 20261211180947_work_watchers, whatever its ID) stays.
-- Additive: the previous hub code starts on this schema.

ALTER TABLE hub.host_request DROP CONSTRAINT host_request_type_check;
ALTER TABLE hub.host_request ADD CONSTRAINT host_request_type_check CHECK (type IN (
  'host.exec', 'host.file', 'host.applescript', 'host.browser.navigate', 'host.browser.snapshot', 'host.browser.click',
  'host.browser.type', 'host.browser.evaluate', 'host.browser.screenshot'))
  NOT VALID;

DO $kinds$
DECLARE
  admitted text;
BEGIN
  SELECT string_agg(quote_literal(kind), ', ' ORDER BY kind) INTO STRICT admitted FROM (
    SELECT named[1] AS kind
      FROM pg_constraint c, regexp_matches(pg_get_constraintdef(c.oid), '''([a-z_.]+)''::text', 'g') AS named
     WHERE c.conrelid = 'hub.notification'::regclass AND c.conname = 'notification_kind_check'
    UNION
    SELECT 'host.waiting'
  ) kinds;
  ALTER TABLE hub.notification DROP CONSTRAINT notification_kind_check;
  EXECUTE 'ALTER TABLE hub.notification ADD CONSTRAINT notification_kind_check CHECK (kind IN (' || admitted
    || ')) NOT VALID';
END
$kinds$;
