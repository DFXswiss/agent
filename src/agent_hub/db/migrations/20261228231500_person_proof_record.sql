-- 20261228231500_person_proof_record: the proof of a person's GitHub account belongs to one stored record
-- requires: 20261228191500_person_acts_any_repository
--
-- `github_account.proof_account` is the account GitHub named for the token of the person's own record, `proof_record`
-- the ID of that record in `hub.credential` and `proof_sig` its signature. The proof counts only while the person's
-- primary `github` record has exactly this ID and signature and the account is still the named one
-- (`agent_hub.personacts.rights.LIVE`).
--
-- The proof ends with every write of the person's primary `github` record - stored, changed, removed, made primary or
-- not primary any more -, whichever hub writes it: the triggers `credential_ends_proof_*` clear it in the same commit.
-- They ask for the person alone and for no value of the proof, so they wait for a writer of the account who has not
-- committed yet and clear what that one wrote. They lock the account after the record, the order of the hub
-- (`agent_hub.personacts.rights`, "Held"). A backup restore (`agent_hub.restoring`) keeps the proof the file holds.
--
-- `proven_account`, the proof without a record, is dead: `github_account_proof` sets it to null in every write of an
-- account, whoever writes, also in a restore, and the ones of before are cleared here once. The previous hub code,
-- beside this one during a rollout or after a rollback, therefore stores and counts no proof: outside the repositories
-- the hub keeps it reads, shows and writes no pull request. A re-run there it orders without a proof, as before, and
-- an executor of before writes it; ADR-3819 names every pairing ("Consequences"). The same trigger ends a proof as
-- soon as another account than the proven one is named.
--
-- `person_pull.ruled` are those of `methods`, the merge methods the repository's settings allow, that a rule of the base
-- excludes; the person passes over such a rule, and GitHub judges it. Null while the methods are not known, and for a
-- read of before, whose `methods` hold only what the rules allow.
--
-- The three tables are locked together before the first change, and none is held while another one is awaited: the job
-- that reads pull requests locks `person_pull` before `github_account`, a page and the question of an executor lock
-- them the other way round, so either order alone could end in a deadlock with a running hub. After 60 seconds, the
-- lock timeout of the migrations, the run ends as `failed lock` and changes nothing.
--
-- The hub deletes no row (rule E-66). The columns are additive: the previous hub code neither reads nor writes them.

DO $$
DECLARE
  last_try timestamptz := clock_timestamp() + interval '60 seconds';
BEGIN
  LOOP
    BEGIN
      LOCK TABLE hub.person_pull, hub.github_account IN ACCESS EXCLUSIVE MODE NOWAIT;
      LOCK TABLE hub.credential IN SHARE ROW EXCLUSIVE MODE NOWAIT;
      EXIT;
    EXCEPTION WHEN lock_not_available THEN
      IF clock_timestamp() > last_try THEN
        RAISE;
      END IF;
    END;
    PERFORM pg_sleep(0.02);
  END LOOP;
END
$$;

ALTER TABLE hub.person_pull ADD COLUMN ruled text[]
  CHECK (ruled <@ ARRAY['merge', 'squash', 'rebase']);

ALTER TABLE hub.github_account ADD COLUMN proof_account bigint CHECK (proof_account > 0);
ALTER TABLE hub.github_account ADD COLUMN proof_record uuid;
ALTER TABLE hub.github_account ADD COLUMN proof_sig bytea CHECK (octet_length(proof_sig) = 64);
ALTER TABLE hub.github_account ADD CONSTRAINT github_account_proof
  CHECK (num_nulls(proof_account, proof_record, proof_sig) IN (0, 3));

CREATE FUNCTION hub.github_account_proof() RETURNS trigger
  LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
BEGIN
  NEW.proven_account := NULL;
  IF NEW.proof_account IS DISTINCT FROM NEW.account_id THEN
    NEW.proof_account := NULL;
    NEW.proof_record := NULL;
    NEW.proof_sig := NULL;
  END IF;
  RETURN NEW;
END
$$;
REVOKE ALL ON FUNCTION hub.github_account_proof() FROM PUBLIC;

CREATE TRIGGER github_account_proof BEFORE INSERT OR UPDATE ON hub.github_account
  FOR EACH ROW EXECUTE FUNCTION hub.github_account_proof();
ALTER TABLE hub.github_account ENABLE ALWAYS TRIGGER github_account_proof;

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
  UPDATE hub.github_account SET proof_account = NULL, proof_record = NULL, proof_sig = NULL WHERE user_id = person;
  IF TG_OP = 'UPDATE' AND NEW.owner_id <> OLD.owner_id THEN
    UPDATE hub.github_account SET proof_account = NULL, proof_record = NULL, proof_sig = NULL
      WHERE user_id = NEW.owner_id;
  END IF;
  RETURN NULL;
END
$$;
REVOKE ALL ON FUNCTION hub.credential_ends_proof() FROM PUBLIC;

CREATE TRIGGER credential_ends_proof_insert AFTER INSERT ON hub.credential FOR EACH ROW
  WHEN (NEW.kind = 'github' AND NEW.owner_kind = 'user' AND NEW.is_primary)
  EXECUTE FUNCTION hub.credential_ends_proof();
CREATE TRIGGER credential_ends_proof_update AFTER UPDATE ON hub.credential FOR EACH ROW
  WHEN ((OLD.kind = 'github' AND OLD.owner_kind = 'user' AND OLD.is_primary)
    OR (NEW.kind = 'github' AND NEW.owner_kind = 'user' AND NEW.is_primary))
  EXECUTE FUNCTION hub.credential_ends_proof();
CREATE TRIGGER credential_ends_proof_delete AFTER DELETE ON hub.credential FOR EACH ROW
  WHEN (OLD.kind = 'github' AND OLD.owner_kind = 'user' AND OLD.is_primary)
  EXECUTE FUNCTION hub.credential_ends_proof();
ALTER TABLE hub.credential ENABLE ALWAYS TRIGGER credential_ends_proof_insert;
ALTER TABLE hub.credential ENABLE ALWAYS TRIGGER credential_ends_proof_update;
ALTER TABLE hub.credential ENABLE ALWAYS TRIGGER credential_ends_proof_delete;
