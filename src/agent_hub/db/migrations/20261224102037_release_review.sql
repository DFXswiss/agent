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
-- The hub deletes no row (rule E-66). Additive: the previous hub code neither reads nor writes the table and never
-- stores a request of the new kind.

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
                                  'review_refused', 'review_stale', 'review_invalid', 'review_unreachable')),
  outcome_at        timestamptz,
  created_at        timestamptz NOT NULL,
  CHECK ((outcome IS NULL) = (outcome_at IS NULL))
);

CREATE TRIGGER release_review_history AFTER UPDATE OR DELETE ON hub.release_review
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('wg', 'wg_id', 'release_id', '', '', '');

REVOKE ALL ON hub.release_review FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.release_review TO {writer};
