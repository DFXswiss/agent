-- 20261227164000_subscription_owner_address: no subscription record without its sealed e-mail address
-- requires: 20261227125214_credential_update_history
--
-- ADR-1892 section 6e. `address` is the e-mail address of a subscription record of either agent program, sealed under
-- the owner's credential key of the epoch `address_epoch` (04-crypto.md section 4.4d); the hub cannot read it.
-- `credential_address` refuses such a record without it, whichever code writes it. Only a record from before this
-- migration carries the mark `address_legacy` instead: the trigger refuses the mark on every other record and ends it
-- with the first address for good. The owner of the table is excepted for an insert, because a restore of a backup
-- brings the marked records back; the hub writes with another role.
--
-- The previous hub code runs on this schema with one exception, which is this migration's purpose: it cannot create a
-- subscription record any more. Its updates of stored records keep working.
--
-- The history triggers of a secret leave the sealed address out, as they leave out its ciphertext. They are replaced in
-- this file's transaction after the marks are set, so the marks write no history.

DROP TRIGGER credential_history ON hub.credential;
DROP TRIGGER credential_history_updates ON hub.credential;

ALTER TABLE hub.credential
  ADD COLUMN address text NULL CHECK (address IS NULL OR length(address) = 496),
  ADD COLUMN address_epoch integer NULL CHECK (address_epoch IS NULL OR address_epoch >= 1),
  ADD COLUMN address_legacy boolean NOT NULL DEFAULT false;
UPDATE hub.credential SET address_legacy = true WHERE kind IN ('claude_subscription', 'openai_subscription');
ALTER TABLE hub.credential ADD CONSTRAINT credential_address CHECK (
  (address IS NULL) = (address_epoch IS NULL)
  AND CASE WHEN kind IN ('claude_subscription', 'openai_subscription')
    THEN (address IS NULL) = address_legacy
    ELSE address IS NULL AND NOT address_legacy END
);
CREATE INDEX credential_address_legacy ON hub.credential (id) WHERE address_legacy;

CREATE FUNCTION hub.credential_address() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF NEW.address IS NOT NULL THEN
    NEW.address_legacy := false;
  ELSIF TG_OP = 'UPDATE' THEN
    IF NOT OLD.address_legacy THEN
      RAISE EXCEPTION 'a stored subscription address never ends' USING ERRCODE = 'check_violation';
    END IF;
  ELSIF NOT pg_catalog.pg_has_role(current_user, (SELECT c.relowner FROM pg_catalog.pg_class c WHERE c.oid = TG_RELID),
    'USAGE') THEN
    RAISE EXCEPTION 'a new subscription needs its address' USING ERRCODE = 'check_violation';
  END IF;
  RETURN NEW;
END
$$;
REVOKE ALL ON FUNCTION hub.credential_address() FROM PUBLIC;
CREATE TRIGGER credential_address BEFORE INSERT OR UPDATE ON hub.credential
  FOR EACH ROW WHEN (NEW.address_legacy) EXECUTE FUNCTION hub.credential_address();
ALTER TABLE hub.credential ENABLE ALWAYS TRIGGER credential_address;

CREATE TRIGGER credential_history BEFORE DELETE ON hub.credential
  FOR EACH ROW
  WHEN (OLD.kind NOT IN ('orchestrator_instructions', 'orchestrator_mission', 'orchestrator_repositories',
    'orchestrator_state', 'personal_rules'))
  EXECUTE FUNCTION hub.keep_row('owner', 'owner_id', 'id', 'address,ct,record_digest', '', '');
CREATE TRIGGER credential_history_updates AFTER UPDATE ON hub.credential
  REFERENCING OLD TABLE AS old_records NEW TABLE AS new_records FOR EACH STATEMENT
  EXECUTE FUNCTION hub.keep_credential_updates('address,ct,record_digest',
    'orchestrator_instructions,orchestrator_mission,orchestrator_repositories,orchestrator_state,personal_rules');

ALTER TABLE hub.subscription_need DROP CONSTRAINT subscription_need_cause_check;
ALTER TABLE hub.subscription_need ADD CONSTRAINT subscription_need_cause_check
  CHECK (cause IN ('token_expiring', 'token_expired', 'token_refused', 'renewal_failed', 'address_unknown',
    'login_incomplete', 'unreadable'));
ALTER TABLE hub.subscription_need
  ADD COLUMN record_version integer NULL,
  ADD CONSTRAINT subscription_need_record_version CHECK ((cause = 'login_incomplete') = (record_version IS NOT NULL));
CREATE INDEX subscription_need_incomplete ON hub.subscription_need (credential_id) WHERE cause = 'login_incomplete';
