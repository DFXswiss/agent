-- 20261222135549_credential_digest: the digest of a record's stored bytes, kept by a trigger (ADR-1963)
-- requires: 20261210092540_row_history
--
-- The stored verdict of a record in the prepared candidate lists of the access decision (`hub.access_candidate`,
-- migration 20261222133005_access_candidate) is bound by its MAC to the SHA-256 of the record's exact stored bytes:
-- header, ciphertext and signature, each prefixed with its length (8 bytes, big-endian). The decision read that digest
-- by hashing every candidate's bytes in its statement, which at the largest ciphertext a record may have does not fit
-- 100 ms for 1,000 candidates. `record_digest` keeps it in the row instead: the trigger `credential_digest` computes
-- it from the new row's bytes on every insert and on every update of the bytes or of the digest itself and ignores
-- what a writer sends for the column, so only the table's owner (who can disable triggers) could store another value.
-- A generated column cannot hold it: `convert_to`, which gives the header's bytes, is not immutable.
--
-- The column only adds what the hub derives from the stored bytes: nothing received is deleted or overwritten. The
-- existing rows get it by an update of the column alone, which the trigger computes; the history triggers leave it out
-- like the ciphertext (argument 3 of `hub.keep_row()`), so that update keeps no history row and no history row holds
-- it. Additive: the previous hub code starts on this schema, never names the column, and its writes keep it current
-- through the trigger.

ALTER TABLE hub.credential ADD COLUMN record_digest bytea;

CREATE FUNCTION hub.credential_digest() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  NEW.record_digest := sha256(
    int8send(octet_length(NEW.header_text)::bigint) || convert_to(NEW.header_text, 'UTF8')
    || int8send(octet_length(NEW.ct)::bigint) || NEW.ct
    || int8send(octet_length(NEW.sig)::bigint) || NEW.sig
  );
  RETURN NEW;
END
$$;

CREATE TRIGGER credential_digest BEFORE INSERT OR UPDATE OF header_text, ct, sig, record_digest ON hub.credential
  FOR EACH ROW EXECUTE FUNCTION hub.credential_digest();

DROP TRIGGER credential_history_rules ON hub.credential;
DROP TRIGGER credential_history ON hub.credential;
CREATE TRIGGER credential_history_rules BEFORE UPDATE OR DELETE ON hub.credential
  FOR EACH ROW
  WHEN (OLD.kind = 'personal_rules') EXECUTE FUNCTION hub.keep_row('owner', 'owner_id', 'id', 'record_digest', '', '');
CREATE TRIGGER credential_history BEFORE UPDATE OR DELETE ON hub.credential
  FOR EACH ROW
  WHEN (OLD.kind <> 'personal_rules') EXECUTE FUNCTION hub.keep_row('owner', 'owner_id', 'id', 'ct,record_digest', '', '');

UPDATE hub.credential SET record_digest = NULL;
ALTER TABLE hub.credential ALTER COLUMN record_digest SET NOT NULL;
