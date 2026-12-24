-- 20261224012514_request_binding_kept: a write of the previous hub code never overwrites a login request's binding in hub.request_binding (Review 2 of #2401)
-- requires: 20261224005232_request_binding
--
-- ADR-1882 as amended on 2026-12-23, Review 2 of #2401 at c628f05e, finding 1. The hub of this change binds a
-- `program.login` to its record in `hub.request_binding` only and leaves `hub.device_request.credential_id` NULL. After
-- a rollback, the hub code of #2325 binds in that column alone (`requests.store.bind_record`: `UPDATE hub.device_request
-- SET credential_id = COALESCE(credential_id, <record>) WHERE id = <request> AND kind = 'program.login' RETURNING
-- credential_id`, in the transaction of the record's write). A repeat of the login's write that names a new record ID -
-- the slot read empty after the person deleted the record while the request was active - would then find the column
-- NULL and bind the new record, a second record of the same login.
--
-- The trigger `device_request_binding_kept` therefore refuses a statement that sets the column of a request bound in
-- `hub.request_binding` to another record (`BEFORE UPDATE OF credential_id`), by the constraint name
-- `device_request_binding_kept` (`check_violation`): the previous code's write fails as a whole and rolls back with its
-- record, so the request keeps the first record ID it bound. That code maps no database error, so its answer is `500`;
-- the runner does not repeat it (`credentials.cache._transient` repeats only `hub_unreachable`, after 1, 2 and 4 s),
-- so the login ends as failed and the person logs in again. The same record, or a request without a binding in the
-- table, passes as before: a repeat of the same sealed write after a deletion can store that record again under the
-- previous code, as before this change. No deletion changes.
--
-- Locks: the trigger runs inside that `UPDATE`, which already holds the request's row; it reads `hub.request_binding`
-- by its primary key with a plain read, which takes no row lock and waits for nothing. The hub of this change never
-- updates the column, and a request's transitions never set it, so neither of them fires the trigger. During a backup
-- restore (`agent_hub.restoring`) nothing is refused, as with the other triggers of these migrations.

CREATE FUNCTION hub.device_request_binding_kept() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF current_setting('agent_hub.restoring', true) IS DISTINCT FROM 'on'
      AND EXISTS (SELECT 1 FROM hub.request_binding b WHERE b.request_id = NEW.id
        AND b.credential_id IS DISTINCT FROM NEW.credential_id) THEN
    RAISE EXCEPTION 'a login request stays bound to the record its first stored write named'
      USING ERRCODE = 'check_violation', CONSTRAINT = 'device_request_binding_kept';
  END IF;
  RETURN NEW;
END
$$;
REVOKE ALL ON FUNCTION hub.device_request_binding_kept() FROM PUBLIC;
CREATE TRIGGER device_request_binding_kept BEFORE UPDATE OF credential_id ON hub.device_request
  FOR EACH ROW EXECUTE FUNCTION hub.device_request_binding_kept();
ALTER TABLE hub.device_request ENABLE ALWAYS TRIGGER device_request_binding_kept;
