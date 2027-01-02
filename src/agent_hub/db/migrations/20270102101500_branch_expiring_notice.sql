-- 20270102101500_branch_expiring_notice: One notice before rows of develop are too old and nobody renews them (ADR-2852)
-- requires: 20270101145900_measuring_standstill_over
--
-- `hub.notification.kind` takes `branch.expiring`, told to the admins of an organization once per repository and episode
-- (`agent_hub.measuring.expiry`); the check is replaced NOT VALID like every earlier change of the kind list, reading
-- the kinds the check admits in the database it runs on.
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
    SELECT 'branch.expiring'
  ) kinds;
  ALTER TABLE hub.notification DROP CONSTRAINT notification_kind_check;
  EXECUTE 'ALTER TABLE hub.notification ADD CONSTRAINT notification_kind_check CHECK (kind IN (' || admitted
    || ')) NOT VALID';
END
$kinds$;
