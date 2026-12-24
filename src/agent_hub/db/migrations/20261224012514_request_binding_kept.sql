-- 20261224012514_request_binding_kept: a write of the previous hub code never overwrites a login request's binding in hub.request_binding (Review 2 of #2401)
-- requires: 20261224005232_request_binding
--
-- ADR-1882 as amended on 2026-12-23, Review 2 of #2401 at c628f05e, finding 1. The hub of this change binds a
-- `program.login` to its record in `hub.request_binding` only and leaves `hub.device_request.credential_id` NULL. After
-- a rollback, the hub code of #2325 binds in that column alone (`requests.store.bind_record`: `UPDATE hub.device_request
-- SET credential_id = COALESCE(credential_id, <record>) WHERE id = <request> AND kind = 'program.login' RETURNING
-- credential_id`, refused when the returned record is not the one it writes). A repeat of the login's write that names
-- a new record ID - the slot read empty after the person deleted the record while the request was active - would then
-- find the column NULL and be bound to the new record, a second record of the same login.
--
-- The trigger `device_request_binding_kept` therefore sets the column to the binding `hub.request_binding` holds for the
-- request whenever a statement sets the column (`BEFORE UPDATE OF credential_id`): the previous code's `RETURNING`
-- shows the request's first binding, and that code refuses the new record ID (`400 request_invalid`) and rolls its write
-- back. Without a binding in the table the column takes the statement's value, as before. No deletion changes.
--
-- Locks: the trigger runs inside that `UPDATE`, which already holds the request's row; it reads `hub.request_binding`
-- by its primary key with a plain read, which takes no row lock and waits for nothing. The hub of this change never
-- updates the column, and a request's transitions never set it, so neither of them fires the trigger. During a backup
-- restore (`agent_hub.restoring`) no row is changed, as with the other triggers of these migrations.

CREATE FUNCTION hub.device_request_binding_kept() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
  bound uuid;
BEGIN
  IF current_setting('agent_hub.restoring', true) IS DISTINCT FROM 'on' THEN
    SELECT b.credential_id INTO bound FROM hub.request_binding b WHERE b.request_id = NEW.id;
    IF bound IS NOT NULL THEN
      NEW.credential_id := bound;
    END IF;
  END IF;
  RETURN NEW;
END
$$;
REVOKE ALL ON FUNCTION hub.device_request_binding_kept() FROM PUBLIC;
CREATE TRIGGER device_request_binding_kept BEFORE UPDATE OF credential_id ON hub.device_request
  FOR EACH ROW EXECUTE FUNCTION hub.device_request_binding_kept();
ALTER TABLE hub.device_request ENABLE ALWAYS TRIGGER device_request_binding_kept;
