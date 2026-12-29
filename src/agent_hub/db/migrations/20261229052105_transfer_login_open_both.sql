-- 20261229052105_transfer_login_open_both: a login of either provider moves only once its former owner has no open login request of that provider
-- requires: 20261223233051_transfer_login_open_any
--
-- ADR-1882 as amended by the owner's order of 2026-12-27 (no difference between the two subscription kinds). A job of
-- section 4 of ADR-1892 now moves a person's primary login of either provider. The trigger
-- `subscription_transfer_item_login_open` held only a login of the second program while its former owner had an active
-- `program.login`; a `claude.login` that is still open could store a fresh record for the former owner's empty slot
-- after the move, a second record of the same login. So the trigger now refuses the item while the former owner has an
-- active (`pending`, `delivered`) login request of the moved login's own provider, a person's own (`org_id` NULL) or an
-- admin's naming the organization (`org_id`), by the same constraint name (`check_violation`), which the hub answers
-- `409 conflict` with the reason `in_use` (`orgowned._mark_done`). It holds for every writer, also the previous hub
-- code. Such a request ends within its 15 minutes, and the move is repeated (`--job`).
--
-- Each lookup reads one partial index that holds only the active login requests of its kind, one probe:
-- `device_request_program_login_open` of `20261223233051_transfer_login_open_any` and the new
-- `device_request_first_login_open`. The trigger function is replaced in place (same name, same trigger). During a
-- backup restore (`agent_hub.restoring`) no restored item is refused.

CREATE INDEX device_request_first_login_open ON hub.device_request ((coalesce(org_id, user_id)))
  WHERE kind = 'claude.login' AND state IN ('pending', 'delivered');

CREATE OR REPLACE FUNCTION hub.subscription_transfer_item_login_open() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
  moved text;
BEGIN
  IF NEW.state = 'done' AND (TG_OP = 'INSERT' OR OLD.state IS DISTINCT FROM 'done')
      AND current_setting('agent_hub.restoring', true) IS DISTINCT FROM 'on' THEN
    SELECT c.kind INTO moved FROM hub.credential c WHERE c.id = NEW.credential_id;
    IF (moved = 'claude_subscription' AND EXISTS (SELECT 1 FROM hub.device_request r
          WHERE coalesce(r.org_id, r.user_id) = NEW.from_owner
            AND r.kind = 'claude.login' AND r.state IN ('pending', 'delivered')))
        OR (moved = 'openai_subscription' AND EXISTS (SELECT 1 FROM hub.device_request r
          WHERE coalesce(r.org_id, r.user_id) = NEW.from_owner
            AND r.kind = 'program.login' AND r.state IN ('pending', 'delivered'))) THEN
      RAISE EXCEPTION 'a login moves only once its former owner has no open login request'
        USING ERRCODE = 'check_violation', CONSTRAINT = 'subscription_transfer_item_login_open';
    END IF;
  END IF;
  RETURN NEW;
END
$$;
REVOKE ALL ON FUNCTION hub.subscription_transfer_item_login_open() FROM PUBLIC;
