-- 20270101040000_core_branch_notice: One notice when a listed branch turns red and one when it is green again (ADR-4979)
-- requires: 20261231070500_core_branch_red
-- requires: 20261231083319_measuring_standstill
--
-- `core_branch_notice` holds at most one row per red phase and side (`red`, `green`), written in the transaction that
-- opens or ends the phase (`agent_hub.pulls.redbranch.notices`): its key is what makes each notice go out once, across
-- restarts and with two jobs at once. `told` are the people it was written for, `ref` the reference of their rows in
-- `hub.notification`. `state` says how far it is: `held` (the phase has no cause but a cancelled run, so nobody is told
-- yet), `none` (nobody to tell), `open` (written, not sent to the browsers yet), `sent`, or `failed` after the last
-- attempt. `attempts` counts the tries to send it; the sixth only finds that the fifth never came to an end.
-- A phase that was red before this migration has no row, so neither its red nor its green is told.
-- `hub.notification.kind` takes `branch.red` and `branch.green`; the check is replaced NOT VALID like every earlier
-- change of the kind list, reading the kinds the check admits in the database it runs on.
-- Additive: the previous hub code neither reads nor writes the table.

CREATE TABLE hub.core_branch_notice (
  red_id    uuid        NOT NULL REFERENCES hub.core_branch_red (id),
  side      text        NOT NULL CHECK (side IN ('red', 'green')),
  org_id    uuid        NOT NULL,
  at        timestamptz NOT NULL,
  ref       text        CHECK (octet_length(ref) BETWEEN 1 AND 2048),
  told      uuid[]      NOT NULL DEFAULT '{{}}',
  state     text        NOT NULL CHECK (state IN ('held', 'none', 'open', 'sent', 'failed')),
  attempts  integer     NOT NULL DEFAULT 0 CHECK (attempts BETWEEN 0 AND 6),
  tried_at  timestamptz,
  PRIMARY KEY (red_id, side),
  CHECK ((state = 'held') = (ref IS NULL))
);
CREATE INDEX core_branch_notice_open ON hub.core_branch_notice (at) WHERE state = 'open';

CREATE TRIGGER core_branch_notice_history AFTER UPDATE OR DELETE ON hub.core_branch_notice
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('org', 'org_id', 'red_id,side', '', '', '');

REVOKE ALL ON hub.core_branch_notice FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.core_branch_notice TO {writer};

DO $kinds$
DECLARE
  admitted text;
BEGIN
  SELECT string_agg(quote_literal(kind), ', ' ORDER BY kind) INTO STRICT admitted FROM (
    SELECT named[1] AS kind
      FROM pg_constraint c, regexp_matches(pg_get_constraintdef(c.oid), '''([a-z_.]+)''::text', 'g') AS named
     WHERE c.conrelid = 'hub.notification'::regclass AND c.conname = 'notification_kind_check'
    UNION
    SELECT unnest(ARRAY['branch.red', 'branch.green'])
  ) kinds;
  ALTER TABLE hub.notification DROP CONSTRAINT notification_kind_check;
  EXECUTE 'ALTER TABLE hub.notification ADD CONSTRAINT notification_kind_check CHECK (kind IN (' || admitted
    || ')) NOT VALID';
END
$kinds$;
