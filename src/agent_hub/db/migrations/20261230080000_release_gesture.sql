-- 20261230080000_release_gesture: every passkey gesture of a release approval counts once, in every encoding (ADR-1821 section 7)
-- requires: 20261219170459_release_approvals
-- requires: 20261224102037_release_review
--
-- A release approval is a WebAuthn assertion of the person's approval passkey over the release text, wrapped as an
-- SSHSIG (`agent_hub.deploy.sshsig`). The hub recognized a repetition by the text of the armored signature, but it
-- verifies the decoded bytes: another line wrapping of the same signature, a needless leading zero of an integer or
-- the other valid form of the ECDSA value `s` (`n - s`) are other texts of the same gesture, so an old approval could
-- order a merge again as if the person had approved anew (Review 2 of #4452, finding 1).
--
-- `release_gesture` keeps what no encoding changes: the approving key's fingerprint and the ECDSA value `r` of the
-- assertion, 32 bytes big-endian. `r` is fixed by the signature's verification and new with every signature the
-- passkey makes (it follows from the random nonce of that signature), so two rows with the same key and `r` are one
-- gesture. Its primary key makes a second use impossible in the database: the insert of an approval and of an
-- approval given again writes the gesture in the same transaction (`agent_hub.release.approvals._keep`), and a gesture
-- used before is refused `signature_used`. `approval_id` is the row of `release_approval` or `release_approval_again`
-- it was given with.
--
-- The stored approvals of both tables are written into the table here, with `r` read from their stored signatures by
-- the same structure the hub parses (SSHSIG, the `webauthn-sk-ecdsa-sha2-nistp256@openssh.com` signature, its two
-- integers); every stored signature passed that parse when it was verified. Where two stored rows are the same
-- gesture, the older one keeps it. The parse function is temporary and ends with the session of the migration.
--
-- Append-only: a gesture is never changed or removed. The hub deletes no row (rule E-66). Additive: the previous hub
-- code neither reads nor writes the table.

CREATE TABLE hub.release_gesture (
  fingerprint  text        NOT NULL CHECK (fingerprint ~ '^SHA256:[A-Za-z0-9+/]{{43}}$'),
  gesture      bytea       NOT NULL CHECK (octet_length(gesture) = 32),
  approval_id  uuid        NOT NULL UNIQUE,
  org_id       uuid        NOT NULL,
  wg_id        uuid        NOT NULL,
  at           timestamptz NOT NULL,
  PRIMARY KEY (fingerprint, gesture)
);

CREATE TRIGGER release_gesture_no_change BEFORE UPDATE OR DELETE ON hub.release_gesture
  FOR EACH ROW EXECUTE FUNCTION hub.refuse_change();
CREATE TRIGGER release_gesture_no_truncate BEFORE TRUNCATE ON hub.release_gesture
  FOR EACH STATEMENT EXECUTE FUNCTION hub.refuse_change();
ALTER TABLE hub.release_gesture ENABLE ALWAYS TRIGGER release_gesture_no_change;
ALTER TABLE hub.release_gesture ENABLE ALWAYS TRIGGER release_gesture_no_truncate;

CREATE FUNCTION pg_temp.release_gesture_r(armored text) RETURNS bytea
  LANGUAGE plpgsql IMMUTABLE SET search_path = pg_catalog, pg_temp AS $$
DECLARE
  blob bytea := decode(regexp_replace(armored, '-----(BEGIN|END) SSH SIGNATURE-----', '', 'g'), 'base64');
  pos integer := 10;
  size integer;
  r bytea;
BEGIN
  -- magic and version (10 bytes), then the strings key, namespace, reserved and hash algorithm
  FOR i IN 1..4 LOOP
    size := (get_byte(blob, pos) << 24) | (get_byte(blob, pos + 1) << 16) | (get_byte(blob, pos + 2) << 8)
      | get_byte(blob, pos + 3);
    pos := pos + 4 + size;
  END LOOP;
  -- the signature string, inside it the signature type and the string of the two integers, the first one `r`
  pos := pos + 4;
  size := (get_byte(blob, pos) << 24) | (get_byte(blob, pos + 1) << 16) | (get_byte(blob, pos + 2) << 8)
    | get_byte(blob, pos + 3);
  pos := pos + 4 + size + 4;
  size := (get_byte(blob, pos) << 24) | (get_byte(blob, pos + 1) << 16) | (get_byte(blob, pos + 2) << 8)
    | get_byte(blob, pos + 3);
  r := substring(blob FROM pos + 5 FOR size);
  r := ltrim(r, '\x00'::bytea);
  RETURN decode(repeat('00', 32 - octet_length(r)), 'hex') || r;
END
$$;

INSERT INTO hub.release_gesture (fingerprint, gesture, approval_id, org_id, wg_id, at)
SELECT fingerprint, pg_temp.release_gesture_r(signature), id, org_id, wg_id, at FROM (
  SELECT id, org_id, wg_id, fingerprint, signature, at FROM hub.release_approval
  UNION ALL
  SELECT id, org_id, wg_id, fingerprint, signature, at FROM hub.release_approval_again
) given
ORDER BY at, id
ON CONFLICT DO NOTHING;

DROP FUNCTION pg_temp.release_gesture_r(text);

REVOKE ALL ON hub.release_gesture FROM PUBLIC;
GRANT SELECT, INSERT ON hub.release_gesture TO {writer};
