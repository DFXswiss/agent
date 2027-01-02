-- 20270101145900_measuring_standstill_over: One notice when a measuring run stands still no more (ADR-2852)
-- requires: 20270101040000_core_branch_notice
--
-- `hub.notification.kind` takes `measuring.standstill_over`, told once per standstill to the person who was told of its
-- begin (`agent_hub.notifications.rules.standstill_over_rule`); the check is replaced NOT VALID like every earlier
-- change of the kind list, reading the kinds the check admits in the database it runs on.
-- Additive: the previous hub code neither reads nor writes the kind.

DO $kinds$
DECLARE
  admitted text;
BEGIN
  SELECT string_agg(quote_literal(kind), ', ' ORDER BY kind) INTO STRICT admitted FROM (
    SELECT named[1] AS kind
      FROM pg_constraint c, regexp_matches(pg_get_constraintdef(c.oid), '''([a-z_.]+)''::text', 'g') AS named
     WHERE c.conrelid = 'hub.notification'::regclass AND c.conname = 'notification_kind_check'
    UNION
    SELECT 'measuring.standstill_over'
  ) kinds;
  ALTER TABLE hub.notification DROP CONSTRAINT notification_kind_check;
  EXECUTE 'ALTER TABLE hub.notification ADD CONSTRAINT notification_kind_check CHECK (kind IN (' || admitted
    || ')) NOT VALID';
END
$kinds$;
