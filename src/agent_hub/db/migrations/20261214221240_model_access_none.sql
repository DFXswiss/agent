-- 20261214221240_model_access_none: the notification model.access_none tells the admins of an organization that no subscription of it is usable until a release
-- requires: 20261212154500_direct_messages
--
-- `hub.notification.kind` takes `model.access_none`, an organization-level notification (no task) to every admin of
-- an organization when the hub's access decision orders a session a wait while no subscription of the organization is
-- usable (`agent_hub.models.access._outage`, `agent_hub.notifications.rules.no_access_rule`), once per outage; its
-- `ref` is the release, NULL while nobody knows it. The check is replaced NOT VALID like every earlier change of the kind list: every existing row has an
-- old value. The kind list is not written out: like 20261212145433_host_bridge_apps, this migration reads the kinds the
-- check admits in the database it runs on and adds `model.access_none` to them, so every kind another migration
-- admitted before it stays.
-- Additive: the previous hub code starts on this schema.

DO $kinds$
DECLARE
  admitted text;
BEGIN
  SELECT string_agg(quote_literal(kind), ', ' ORDER BY kind) INTO STRICT admitted FROM (
    SELECT named[1] AS kind
      FROM pg_constraint c, regexp_matches(pg_get_constraintdef(c.oid), '''([a-z_.]+)''::text', 'g') AS named
     WHERE c.conrelid = 'hub.notification'::regclass AND c.conname = 'notification_kind_check'
    UNION
    SELECT 'model.access_none'
  ) kinds;
  ALTER TABLE hub.notification DROP CONSTRAINT notification_kind_check;
  EXECUTE 'ALTER TABLE hub.notification ADD CONSTRAINT notification_kind_check CHECK (kind IN (' || admitted
    || ')) NOT VALID';
END
$kinds$;
