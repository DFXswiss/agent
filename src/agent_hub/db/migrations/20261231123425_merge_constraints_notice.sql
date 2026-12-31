-- 20261231123425_merge_constraints_notice: the notification workgroup.merge_constraints (ADR-1316 D-7)
-- requires: 20261221150000_deploy_attention
--
-- `hub.notification.kind` takes `workgroup.merge_constraints`: the hub keeps no current merge constraints of a
-- workgroup's newest settings event, so it merges nothing for it (`agent_hub.notifications.constraints`), told to the
-- admins of the organization once per workgroup and settings event. The check is replaced NOT VALID like every earlier
-- change of the kind list, reading the kinds it admits in the database it runs on (as 20261221150000_deploy_attention
-- does). `notification_merge_constraints` finds whether an admin was told of the event already.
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
    SELECT 'workgroup.merge_constraints'
  ) kinds;
  ALTER TABLE hub.notification DROP CONSTRAINT notification_kind_check;
  EXECUTE 'ALTER TABLE hub.notification ADD CONSTRAINT notification_kind_check CHECK (kind IN (' || admitted
    || ')) NOT VALID';
END
$kinds$;

CREATE INDEX notification_merge_constraints ON hub.notification (wg_id, recipient_id, ref)
  WHERE kind = 'workgroup.merge_constraints';
