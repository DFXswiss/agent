-- 20261224102037_release_review: the GitHub approval a release approval orders (ADR-1821 section 7)
-- requires: 20261219170459_release_approvals
-- requires: 20261214065326_second_program_credentials
--
-- The approval that orders the merge of a release (ADR-1821 section 5) also releases one device request of the new kind
-- `github.release_review`: the device submits the approving person's GitHub review of exactly the released commit through
-- that person's own connected account (ADR-1821 section 7). `device_request.kind` takes the kind.
--
-- `release_review` is that one review per release request: the device request, the merge request that waits for it, the
-- person, the device and - once the device answered - its outcome as a plain code (`given`, or why it wrote no review;
-- the sealed answer itself is for the person only). `outcome` is set once; a request that ended without one keeps NULL.
-- When the merge request was refused for want of the review and the person approves the same release again, the row takes
-- the new device request and merge request; the row history keeps the earlier ones.
--
-- `written_at` is the time the hub last let the central executor write the review: it is set before the write, and
-- another write follows only once facts read after it show that no review came of it (rule E-93, point 8). `writes`
-- counts them for the present device request, so the hub bounds them.
--
-- `release_fact` keeps in addition the GitHub accounts whose newest opinion approves exactly `head_sha`: `approved_by`
-- those that may push to the repository, `approved_no_access` the others, whose approval GitHub does not count. NULL is
-- a row the previous hub code wrote: not read yet.
--
-- `release_approval_again` is the gesture of an approval given again with a key that approved the release before
-- (`release_approval` keeps one row per key): append-only, it counts nothing and only answers a retry whose reply was
-- lost.
--
-- The hub deletes no row (rule E-66). Additive: the previous hub code neither reads nor writes the tables and the
-- columns and never stores a request of the new kind.

ALTER TABLE hub.device_request DROP CONSTRAINT device_request_kind_check;
ALTER TABLE hub.device_request ADD CONSTRAINT device_request_kind_check
  CHECK (kind IN ('github.connect', 'claude.login', 'credential.check', 'mailbox.check', 'github.pull_status',
    'vnc.open', 'mac.restore', 'process.profile', 'terminal.attach', 'telegram.link', 'model.check', 'model.login',
    'program.login', 'github.release_review'));

CREATE TABLE hub.release_review (
  release_id        uuid        PRIMARY KEY REFERENCES hub.release_request (id),
  org_id            uuid        NOT NULL,
  wg_id             uuid        NOT NULL,
  request_id        uuid        NOT NULL UNIQUE,
  merge_request_id  uuid        NOT NULL UNIQUE,
  person_id         uuid        NOT NULL,
  device_id         uuid        NOT NULL,
  outcome           text        CHECK (outcome IN ('given', 'review_not_connected', 'review_no_access',
                                  'review_refused', 'review_stale', 'review_invalid', 'review_unreachable',
                                  'review_facts_missing')),
  outcome_at        timestamptz,
  written_at        timestamptz,
  writes            smallint    NOT NULL DEFAULT 0 CHECK (writes BETWEEN 0 AND 100),
  created_at        timestamptz NOT NULL,
  CHECK ((outcome IS NULL) = (outcome_at IS NULL))
);

CREATE TRIGGER release_review_history AFTER UPDATE OR DELETE ON hub.release_review
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('wg', 'wg_id', 'release_id', '', '', '');

ALTER TABLE hub.release_fact ADD COLUMN approved_by bigint[];
ALTER TABLE hub.release_fact ADD COLUMN approved_no_access bigint[];

CREATE TABLE hub.release_approval_again (
  id             uuid        PRIMARY KEY,
  release_id     uuid        NOT NULL REFERENCES hub.release_request (id),
  org_id         uuid        NOT NULL,
  wg_id          uuid        NOT NULL,
  person_id      uuid        NOT NULL,
  credential_id  bytea       NOT NULL CHECK (octet_length(credential_id) BETWEEN 1 AND 1023),
  fingerprint    text        NOT NULL CHECK (fingerprint ~ '^SHA256:[A-Za-z0-9+/]{{43}}$'),
  signature      text        NOT NULL CHECK (octet_length(signature) BETWEEN 1 AND 16384),
  at             timestamptz NOT NULL
);
CREATE INDEX release_approval_again_release ON hub.release_approval_again (release_id);

CREATE TRIGGER release_approval_again_no_change BEFORE UPDATE OR DELETE ON hub.release_approval_again
  FOR EACH ROW EXECUTE FUNCTION hub.refuse_change();
CREATE TRIGGER release_approval_again_no_truncate BEFORE TRUNCATE ON hub.release_approval_again
  FOR EACH STATEMENT EXECUTE FUNCTION hub.refuse_change();
ALTER TABLE hub.release_approval_again ENABLE ALWAYS TRIGGER release_approval_again_no_change;
ALTER TABLE hub.release_approval_again ENABLE ALWAYS TRIGGER release_approval_again_no_truncate;

REVOKE ALL ON hub.release_review, hub.release_approval_again FROM PUBLIC;
GRANT SELECT, INSERT ON hub.release_approval_again TO {writer};
GRANT SELECT, INSERT, UPDATE ON hub.release_review TO {writer};
