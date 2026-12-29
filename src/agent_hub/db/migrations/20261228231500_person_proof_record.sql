-- 20261228231500_person_proof_record: the proof of a person's GitHub account belongs to one stored record
-- requires: 20261228191500_person_acts_any_repository
--
-- `github_account.proof_account` is the account GitHub named for the token of the person's own record, and `proof_sig`
-- the signature of exactly that record. The proof counts only while the person's primary `github` record in
-- `hub.credential` carries that signature and the account is still the named one, so removing, replacing or exchanging
-- the record ends it with the same commit, whichever route does it. `proven_account`, the proof without a record, is
-- read no more: every proof of before ends here, and the clients repeat it by themselves.
--
-- The previous hub code still counts `proven_account`, beside this one during a rollout and after a rollback. So the
-- old proofs are cleared here, this hub never writes one, and the triggers `credential_ends_proof_*` clear the one the
-- previous hub code wrote with every write of the person's primary `github` record, in the same commit, whichever hub
-- writes the record. They lock the account after the record, the order of the hub (`agent_hub.personacts.rights`).
-- A backup restore (`agent_hub.restoring`) keeps what the file holds.
--
-- `person_pull.ruled` are those of `methods`, the merge methods the repository's settings allow, that a rule of the base
-- excludes; the person passes over such a rule, and GitHub judges it. Null while the methods are not known, and for a
-- read of before, whose `methods` hold only what the rules allow.
--
-- The hub deletes no row (rule E-66). The columns are additive: the previous hub code neither reads nor writes them.

ALTER TABLE hub.github_account ADD COLUMN proof_account bigint CHECK (proof_account > 0);
ALTER TABLE hub.github_account ADD COLUMN proof_sig bytea CHECK (octet_length(proof_sig) = 64);
ALTER TABLE hub.github_account ADD CONSTRAINT github_account_proof
  CHECK ((proof_account IS NULL) = (proof_sig IS NULL));

UPDATE hub.github_account SET proven_account = NULL WHERE proven_account IS NOT NULL;

CREATE FUNCTION hub.credential_ends_proof() RETURNS trigger
  LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
DECLARE
  person uuid;
BEGIN
  IF current_setting('agent_hub.restoring', true) IS NOT DISTINCT FROM 'on' THEN
    RETURN NULL;
  END IF;
  IF TG_OP = 'INSERT' THEN
    person := NEW.owner_id;
  ELSE
    person := OLD.owner_id;
  END IF;
  UPDATE hub.github_account SET proven_account = NULL WHERE user_id = person AND proven_account IS NOT NULL;
  RETURN NULL;
END
$$;
REVOKE ALL ON FUNCTION hub.credential_ends_proof() FROM PUBLIC;

CREATE TRIGGER credential_ends_proof_insert AFTER INSERT ON hub.credential FOR EACH ROW
  WHEN (NEW.kind = 'github' AND NEW.owner_kind = 'user' AND NEW.is_primary)
  EXECUTE FUNCTION hub.credential_ends_proof();
CREATE TRIGGER credential_ends_proof_update AFTER UPDATE ON hub.credential FOR EACH ROW
  WHEN (OLD.kind = 'github' AND OLD.owner_kind = 'user' AND (OLD.is_primary OR NEW.is_primary)
    AND (OLD.sig, OLD.is_primary, OLD.owner_id) IS DISTINCT FROM (NEW.sig, NEW.is_primary, NEW.owner_id))
  EXECUTE FUNCTION hub.credential_ends_proof();
CREATE TRIGGER credential_ends_proof_delete AFTER DELETE ON hub.credential FOR EACH ROW
  WHEN (OLD.kind = 'github' AND OLD.owner_kind = 'user' AND OLD.is_primary)
  EXECUTE FUNCTION hub.credential_ends_proof();

ALTER TABLE hub.person_pull ADD COLUMN ruled text[]
  CHECK (ruled <@ ARRAY['merge', 'squash', 'rebase']);
