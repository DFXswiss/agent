-- 20261223233051_transfer_login_open_any: a move of a login waits for every open login request of its former owner, bound or not (Review 2 of #2325)
-- requires: 20261223200001_transfer_login_replay_order
--
-- ADR-1882 as amended on 2026-12-23, Review 2 of #2325 at edf46f23. The trigger `subscription_transfer_item_login_open`
-- of `20261223200001_transfer_login_replay_order` held a move of a login only while its former owner had an active
-- `program.login` without a binding. A bound request whose answer was lost can still be repeated through the previous
-- hub code, which never checks the binding (`requests.store.bind_record`): after the move it would store a fresh record
-- for the former owner's empty slot, a second record of the same login. So the trigger now refuses the item while the
-- former owner has any active (`pending`, `delivered`) `program.login`, bound or not - the person's own (`org_id` NULL,
-- `user_id` the person) or an admin's naming the organization (`org_id`) -, by the same constraint name
-- (`check_violation`), which the hub answers `409 conflict` with the reason `in_use` (`orgowned._mark_done`).
--
-- The guarantee for the roll-out: a request that may still write blocks every move of its owner's login, for every
-- writer, also the previous hub code; once it was answered, failed or expired, no hub version lets it write
-- (`authorizes_write` reads `active` in every version), so no write of a request started before a move ever lands
-- after it. Such a request ends within its 15 minutes, and the move is repeated (`--job`).
--
-- The lookup reads the partial index `device_request_program_login_open`, which holds only the active login requests,
-- one probe; it replaces `device_request_program_login_unbound`, which held only the unbound ones. The trigger function
-- is replaced in place (same name, same trigger), so no trigger changes. During a backup restore
-- (`agent_hub.restoring`) no restored item is refused.

CREATE INDEX device_request_program_login_open ON hub.device_request ((coalesce(org_id, user_id)))
  WHERE kind = 'program.login' AND state IN ('pending', 'delivered');

CREATE OR REPLACE FUNCTION hub.subscription_transfer_item_login_open() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF NEW.state = 'done' AND (TG_OP = 'INSERT' OR OLD.state IS DISTINCT FROM 'done')
      AND current_setting('agent_hub.restoring', true) IS DISTINCT FROM 'on'
      AND EXISTS (SELECT 1 FROM hub.credential c WHERE c.id = NEW.credential_id AND c.kind = 'openai_subscription')
      AND EXISTS (SELECT 1 FROM hub.device_request r WHERE coalesce(r.org_id, r.user_id) = NEW.from_owner
        AND r.kind = 'program.login' AND r.state IN ('pending', 'delivered')) THEN
    RAISE EXCEPTION 'a login moves only once its former owner has no open login request'
      USING ERRCODE = 'check_violation', CONSTRAINT = 'subscription_transfer_item_login_open';
  END IF;
  RETURN NEW;
END
$$;
REVOKE ALL ON FUNCTION hub.subscription_transfer_item_login_open() FROM PUBLIC;

DROP INDEX hub.device_request_program_login_unbound;
