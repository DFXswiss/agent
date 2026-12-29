-- 20261229003400_access_limit_by_record: a limit of an own subscription names the record it holds for
-- requires: 20261229001031_subscription_state_by_record
-- requires: 20261214163844_access_limit_ended_by
--
-- ADR-1892 section 6h. A limit of a further subscription is kept under the record's ID (`access_key`); one of the
-- subscription an order without an ID means is kept under `own:<owner>` or `own:<family>:<owner>`.
-- `hub.access_limit.credential_id` names the record such a limit holds for; it is null for every other key, and while
-- the owner holds no such record.
--
-- The database keeps the column, whichever code writes the limit, the previous hub code during the roll-out and after a
-- rollback included:
--
-- - a new limit gets the owner's primary record of the key's program (`access_limit_record`);
-- - a record that becomes a primary one takes over the open limits of its owner's key (`credential_limits_stored`,
--   `credential_limits_moved`): a login of the same account keeps its marks, as before, and the end of the blocks and
--   of the marks of another account (`agent_hub.models.limits.renewed`, `renewed_marks`) reads the key as before;
-- - a record that is a primary one no more, or has another owner, gives them back; what goes with it is kept under its
--   ID (`agent_hub.models.limits.carry`).
--
-- So an open limit is found by the key exactly when it is found by the record, and no limit ends, begins or changes
-- with this file. `access_key` stays as it is: the previous hub code reads and ends the same rows.
--
-- Of the ended limits those since the record was created name it as well; older ones may be of a record before it and
-- name none. The rows are found by `access_limit_key`, owner by owner; the limits of the other keys are not read.
--
-- Locks: writers and readers of `hub.access_limit` and writers of `hub.credential` wait from here until the migrations
-- commit. Both locks are taken at once or neither (a credential route and a push take the two in either order), trying
-- for at most 60 s as `agent_hub.db.migrate` waits (`LOCK_TIMEOUT_MS`); then the run ends as `failed lock` and has
-- changed nothing. The indexes of the column are built after it without a lock (`20261229003401_access_limit_record`).
DO $$
DECLARE
  begun timestamptz := clock_timestamp();
BEGIN
  LOOP
    BEGIN
      LOCK TABLE hub.access_limit IN ACCESS EXCLUSIVE MODE NOWAIT;
      LOCK TABLE hub.credential IN SHARE ROW EXCLUSIVE MODE NOWAIT;
      RETURN;
    EXCEPTION WHEN lock_not_available THEN
      IF clock_timestamp() >= begun + interval '60 seconds' THEN
        RAISE;
      END IF;
    END;
    PERFORM pg_sleep(0.05);
  END LOOP;
END
$$;

ALTER TABLE hub.access_limit ADD COLUMN credential_id uuid NULL;

-- the key an order without an ID keeps its limits under (`agent_hub.models.limits.own_key`)
CREATE FUNCTION hub.own_limit_key(owner uuid, kind text) RETURNS text LANGUAGE sql IMMUTABLE AS $$
  SELECT 'own:' || CASE WHEN kind = 'claude_subscription' THEN '' ELSE split_part(kind, '_subscription', 1) || ':' END
    || owner::text
$$;
REVOKE ALL ON FUNCTION hub.own_limit_key(uuid, text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION hub.own_limit_key(uuid, text) TO {writer};

CREATE FUNCTION hub.access_limit_record() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  SELECT c.id INTO NEW.credential_id FROM hub.credential c
    WHERE c.owner_id = right(NEW.access_key, 36)::uuid AND c.is_primary
      AND c.kind IN ('claude_subscription', 'openai_subscription')
      AND hub.own_limit_key(c.owner_id, c.kind) = NEW.access_key;
  RETURN NEW;
END
$$;
REVOKE ALL ON FUNCTION hub.access_limit_record() FROM PUBLIC;
CREATE TRIGGER access_limit_record BEFORE INSERT ON hub.access_limit
  FOR EACH ROW WHEN (NEW.credential_id IS NULL AND NEW.access_key ~ '^own:([a-z]+:)?[0-9a-f-]{{36}}$'
    AND current_setting('agent_hub.restoring', true) IS DISTINCT FROM 'on')
  EXECUTE FUNCTION hub.access_limit_record();

CREATE FUNCTION hub.credential_limits() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF TG_OP = 'UPDATE' THEN
    IF OLD.is_primary THEN
      UPDATE hub.access_limit SET credential_id = NULL
        WHERE access_key = hub.own_limit_key(OLD.owner_id, OLD.kind) AND ended_at IS NULL AND kind <> 'deferred'
          AND credential_id = OLD.id;
    END IF;
  END IF;
  IF NEW.is_primary THEN
    UPDATE hub.access_limit SET credential_id = NEW.id
      WHERE access_key = hub.own_limit_key(NEW.owner_id, NEW.kind) AND ended_at IS NULL AND kind <> 'deferred'
        AND credential_id IS DISTINCT FROM NEW.id;
  END IF;
  RETURN NULL;
END
$$;
REVOKE ALL ON FUNCTION hub.credential_limits() FROM PUBLIC;
CREATE TRIGGER credential_limits_stored AFTER INSERT ON hub.credential
  FOR EACH ROW WHEN (NEW.is_primary AND NEW.kind IN ('claude_subscription', 'openai_subscription')
    AND current_setting('agent_hub.restoring', true) IS DISTINCT FROM 'on')
  EXECUTE FUNCTION hub.credential_limits();
CREATE TRIGGER credential_limits_moved AFTER UPDATE OF is_primary, owner_id ON hub.credential
  FOR EACH ROW WHEN (NEW.kind IN ('claude_subscription', 'openai_subscription')
    AND (OLD.is_primary, OLD.owner_id) IS DISTINCT FROM (NEW.is_primary, NEW.owner_id))
  EXECUTE FUNCTION hub.credential_limits();

DO $$
DECLARE
  own record;
BEGIN
  FOR own IN SELECT c.id, c.created_at, hub.own_limit_key(c.owner_id, c.kind) AS key FROM hub.credential c
    WHERE c.is_primary AND c.kind IN ('claude_subscription', 'openai_subscription')
  LOOP
    UPDATE hub.access_limit l SET credential_id = own.id
      WHERE l.access_key = own.key AND (l.ended_at IS NULL OR l.at >= own.created_at);
  END LOOP;
END
$$;
