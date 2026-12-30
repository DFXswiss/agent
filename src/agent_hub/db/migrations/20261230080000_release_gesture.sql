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
-- used before is refused `key_used`. `approval_id` is the row of `release_approval` or `release_approval_again` it was
-- given with.
--
-- `hub.release_gesture_r` reads `r` from a stored signature by the same structure the hub parses (SSHSIG, the
-- `webauthn-sk-ecdsa-sha2-nistp256@openssh.com` signature, its two integers). The old tables admit any text of 1 to
-- 16384 bytes, so a text it cannot read - no base64, another structure, cut short, an `r` longer than 32 bytes - never
-- stops this migration nor an insert: the function answers NULL, and the row is kept with `parsed` false and, as its
-- `gesture`, the SHA-256 of `unparsed ` and its approval's ID, so it is recognisable, takes the place of no gesture and
-- its primary key stays unique. Such a row cannot open the repeat check: the hub reads the stored signatures of the
-- key's unread rows with its own parse at every approval (`approvals._used_unparsed`, the partial index
-- `release_gesture_unparsed`), and a text that parse rejects carries no `r` the hub ever verified, so no signature that
-- verifies now can be its gesture in another encoding (follow-up of #4452, point 4). The notice of this migration counts
-- the unread rows and the approvals that repeat an older gesture.
--
-- The previous hub code writes approvals without a gesture until it stops (a rolling start). The triggers
-- `release_approval_gesture` and `release_approval_again_gesture` (`hub.release_gesture_kept`) write the gesture of
-- every approval inserted from now on whose gesture the inserting transaction did not keep first - this hub keeps it
-- before its approval (`_keep`), so its own insert passes - and refuse the insert with `unique_violation` where the key
-- and `r` were used before: the same
-- gesture in another encoding never counts again, whoever writes it (follow-up of #4452, point 5, as
-- `20261223132236_topic_type_list_version` counts the writes of the previous hub code). The triggers are created
-- before the stored rows are read: `CREATE TRIGGER` takes `SHARE ROW EXCLUSIVE` on each approval table, so it waits for
-- every open transaction that writes it and holds every new writer until the migration run's transaction commits; the
-- read below then sees every approval committed before the lock, the trigger every later one, and `ON CONFLICT DO
-- NOTHING` keeps the older of two rows with the same gesture. A restore inserts the exported gestures themselves
-- (`agent_hub.restoring`), so the trigger writes none then.
--
-- Append-only: a gesture is never changed or removed. The hub deletes no row (rule E-66). Additive: the previous hub
-- code neither reads the table nor needs to know it.

CREATE TABLE hub.release_gesture (
  fingerprint  text        NOT NULL CHECK (fingerprint ~ '^SHA256:[A-Za-z0-9+/]{{43}}$'),
  gesture      bytea       NOT NULL CHECK (octet_length(gesture) = 32),
  approval_id  uuid        NOT NULL UNIQUE,
  org_id       uuid        NOT NULL,
  wg_id        uuid        NOT NULL,
  at           timestamptz NOT NULL,
  parsed       boolean     NOT NULL DEFAULT true,
  PRIMARY KEY (fingerprint, gesture)
);
CREATE INDEX release_gesture_unparsed ON hub.release_gesture (fingerprint) WHERE NOT parsed;

CREATE TRIGGER release_gesture_no_change BEFORE UPDATE OR DELETE ON hub.release_gesture
  FOR EACH ROW EXECUTE FUNCTION hub.refuse_change();
CREATE TRIGGER release_gesture_no_truncate BEFORE TRUNCATE ON hub.release_gesture
  FOR EACH STATEMENT EXECUTE FUNCTION hub.refuse_change();
ALTER TABLE hub.release_gesture ENABLE ALWAYS TRIGGER release_gesture_no_change;
ALTER TABLE hub.release_gesture ENABLE ALWAYS TRIGGER release_gesture_no_truncate;

CREATE FUNCTION hub.release_gesture_r(armored text) RETURNS bytea
  LANGUAGE plpgsql IMMUTABLE SET search_path = pg_catalog, pg_temp AS $$
DECLARE
  blob bytea;
  pos integer := 10;
  size integer;
  r bytea;
BEGIN
  blob := decode(regexp_replace(armored, '-----(BEGIN|END) SSH SIGNATURE-----', '', 'g'), 'base64');
  IF substring(blob FROM 1 FOR 6) <> 'SSHSIG'::bytea THEN
    RETURN NULL;
  END IF;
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
  IF substring(blob FROM pos + 5 FOR size) <> 'webauthn-sk-ecdsa-sha2-nistp256@openssh.com'::bytea THEN
    RETURN NULL;
  END IF;
  pos := pos + 4 + size + 4;
  size := (get_byte(blob, pos) << 24) | (get_byte(blob, pos + 1) << 16) | (get_byte(blob, pos + 2) << 8)
    | get_byte(blob, pos + 3);
  r := substring(blob FROM pos + 5 FOR size);
  IF size < 1 OR octet_length(r) <> size THEN
    RETURN NULL;
  END IF;
  r := ltrim(r, '\x00'::bytea);
  IF octet_length(r) NOT BETWEEN 1 AND 32 THEN
    RETURN NULL;
  END IF;
  RETURN decode(repeat('00', 32 - octet_length(r)), 'hex') || r;
EXCEPTION WHEN OTHERS THEN
  RETURN NULL;  -- no base64, cut short or another structure: no gesture the database can read
END
$$;

CREATE FUNCTION hub.release_gesture_kept() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
  r bytea;
BEGIN
  IF current_setting('agent_hub.restoring', true) IS NOT DISTINCT FROM 'on' THEN
    RETURN NULL;  -- a restore inserts the exported gestures themselves
  END IF;
  IF EXISTS (SELECT 1 FROM hub.release_gesture WHERE approval_id = NEW.id) THEN
    RETURN NULL;  -- the inserting transaction kept the gesture first (`agent_hub.release.approvals._keep`)
  END IF;
  r := hub.release_gesture_r(NEW.signature);
  INSERT INTO hub.release_gesture (fingerprint, gesture, approval_id, org_id, wg_id, at, parsed)
    VALUES (NEW.fingerprint, coalesce(r, sha256(convert_to('unparsed ' || NEW.id::text, 'UTF8'))), NEW.id,
      NEW.org_id, NEW.wg_id, NEW.at, r IS NOT NULL)
    ON CONFLICT DO NOTHING;
  IF NOT FOUND THEN  -- the key and `r` were used before: the same gesture in another encoding
    RAISE EXCEPTION 'the gesture of this release approval was used before'
      USING ERRCODE = 'unique_violation', CONSTRAINT = 'release_gesture_pkey';
  END IF;
  RETURN NULL;
END
$$;
CREATE TRIGGER release_approval_gesture AFTER INSERT ON hub.release_approval
  FOR EACH ROW EXECUTE FUNCTION hub.release_gesture_kept();
CREATE TRIGGER release_approval_again_gesture AFTER INSERT ON hub.release_approval_again
  FOR EACH ROW EXECUTE FUNCTION hub.release_gesture_kept();

INSERT INTO hub.release_gesture (fingerprint, gesture, approval_id, org_id, wg_id, at, parsed)
SELECT fingerprint, coalesce(r, sha256(convert_to('unparsed ' || id::text, 'UTF8'))), id, org_id, wg_id, at,
  r IS NOT NULL
FROM (
  SELECT id, org_id, wg_id, fingerprint, at, hub.release_gesture_r(signature) AS r FROM (
    SELECT id, org_id, wg_id, fingerprint, signature, at FROM hub.release_approval
    UNION ALL
    SELECT id, org_id, wg_id, fingerprint, signature, at FROM hub.release_approval_again
  ) given
) AS stored
ORDER BY at, id
ON CONFLICT DO NOTHING;

DO $$
DECLARE
  unparsed bigint;
  repeated bigint;
BEGIN
  SELECT count(*) INTO unparsed FROM hub.release_gesture WHERE NOT parsed;
  SELECT (SELECT count(*) FROM hub.release_approval) + (SELECT count(*) FROM hub.release_approval_again)
    - (SELECT count(*) FROM hub.release_gesture) INTO repeated;
  RAISE NOTICE '20261230080000_release_gesture: % unread signatures (parsed false), % repeated gestures',
    unparsed, repeated;
END
$$;

REVOKE ALL ON FUNCTION hub.release_gesture_r(text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION hub.release_gesture_r(text) TO {writer};
REVOKE ALL ON FUNCTION hub.release_gesture_kept() FROM PUBLIC;
REVOKE ALL ON hub.release_gesture FROM PUBLIC;
GRANT SELECT, INSERT ON hub.release_gesture TO {writer};
