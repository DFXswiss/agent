-- 20261224011451_credential_login_open: a second-program login record is not deleted while its owner has an open login request (Review 2 of #2401)
-- requires: 20261224005232_request_binding
--
-- ADR-1882 as amended on 2026-12-23, Review 2 of #2401 at c628f05e, finding 1. The hub of this change binds a
-- `program.login` to its record in `hub.request_binding` only; the previous hub code reads the binding from the
-- request's row (`hub.device_request.credential_id`). A deletion of the login record while its request is still open
-- empties the owner's slot, and after a rollback the previous hub code would accept the runner's repeat with a new
-- record ID for that empty slot and so recreate the deleted login. The same rule as the move
-- (`subscription_transfer_item_login_open`) therefore holds for a deletion: the trigger `credential_login_open`
-- refuses deleting an `openai_subscription` record while its owner has an active (`pending`, `delivered`)
-- `program.login` - the person's own (`org_id` NULL, `user_id` the person) or an admin's naming the organization
-- (`org_id`) -, by the constraint name `credential_login_open` (`check_violation`), for every writer, also the
-- previous hub code; the hub answers it `409 conflict` with the reason `in_use` (`records.delete_record`). Such a
-- request ends within its 15 minutes, and the person deletes again.
--
-- The lookup reads the requests without a lock, through the partial index `device_request_program_login_open` (one
-- probe), so the deletion takes no lock of a request row and waits for nothing a request's transition holds.
-- Exempt: a backup restore (`agent_hub.restoring`), and a deletion whose owner holds no credential key any more in its
-- transaction (`hub.scope_epoch`, scope `cred`): the release of an unfinished registration deletes the user's key
-- before its records (`agent_hub.auth.jobs.USER_ROWS`), and without a key no write of the owner is verified
-- (`records.verify_record` against `cred_epoch`), so no repeat can recreate the record.

CREATE FUNCTION hub.credential_login_open() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF OLD.kind = 'openai_subscription'
      AND current_setting('agent_hub.restoring', true) IS DISTINCT FROM 'on'
      AND EXISTS (SELECT 1 FROM hub.device_request r WHERE coalesce(r.org_id, r.user_id) = OLD.owner_id
        AND r.kind = 'program.login' AND r.state IN ('pending', 'delivered'))
      AND EXISTS (SELECT 1 FROM hub.scope_epoch e WHERE e.scope = 'cred' AND e.scope_id = OLD.owner_id) THEN
    RAISE EXCEPTION 'a login record is deleted only once its owner has no open login request'
      USING ERRCODE = 'check_violation', CONSTRAINT = 'credential_login_open';
  END IF;
  RETURN OLD;
END
$$;
REVOKE ALL ON FUNCTION hub.credential_login_open() FROM PUBLIC;
CREATE TRIGGER credential_login_open BEFORE DELETE ON hub.credential
  FOR EACH ROW EXECUTE FUNCTION hub.credential_login_open();
ALTER TABLE hub.credential ENABLE ALWAYS TRIGGER credential_login_open;
