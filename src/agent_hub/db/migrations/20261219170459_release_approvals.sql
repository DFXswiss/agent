-- 20261219170459_release_approvals: the release approvals of DFXswiss/agent and the facts of its release pull request (ADR-1821)
-- requires: 20261219035921_merge_request_enqueued
-- requires: 20261216011500_approval_passkey
--
-- `release_request` is one release text `dfx-agent-release-v1` a device proposed for the release pull request
-- `staging` -> `main` of `dfxswiss/agent` (ADR-1821 section 3), written with its first verified approval: the text, the
-- device's signature over it and the proposal entry it came from (`target`, `seq`) are public data the target's device
-- needs anyway. It is `open`, `ordered` once the second approval created its merge request (`merge_request_id`, origin
-- `release`), or `void` when its facts moved or it expired (`reason`); a void request is never counted again.
--
-- `release_approval` is one verified approval: the person, the approval passkey, its key fingerprint and the armored
-- WebAuthn SSHSIG exactly as the browser made it. One per key fingerprint and request (`key_used`); append-only.
--
-- `release_fact` is the hub's background read of GitHub for one open release pull request (ADR-1821 section 9): its
-- head, the head of `main`, GitHub's computed merge with its two parents and tree, and when it was read; a failed read
-- keeps its code (`read_error`). Overwritten by the job `release.facts`; `read_at` is a bump column.
--
-- `merge_request.origin` takes `release`: the request the second approval orders is a person's (the approving person
-- under their release grant), so the constraint of a person's request names both origins.
--
-- The hub deletes no row (rule E-66). Additive: the previous hub code neither reads nor writes the new tables and never
-- writes the origin `release`.

CREATE TABLE hub.release_request (
  id                uuid        PRIMARY KEY,
  request_id        text        NOT NULL CHECK (request_id ~ '^[0-9a-f]{{64}}$'),
  org_id            uuid        NOT NULL,
  wg_id             uuid        NOT NULL,
  number            integer     NOT NULL CHECK (number > 0),
  base              text        NOT NULL CHECK (base ~ '^[0-9a-f]{{40}}$'),
  head              text        NOT NULL CHECK (head ~ '^[0-9a-f]{{40}}$'),
  tree              text        NOT NULL CHECK (tree ~ '^[0-9a-f]{{40}}$'),
  target            uuid        NOT NULL,
  seq               bigint      NOT NULL CHECK (seq > 0),
  text              text        NOT NULL CHECK (octet_length(text) BETWEEN 1 AND 1024),
  proposal_sig      text        NOT NULL CHECK (octet_length(proposal_sig) BETWEEN 1 AND 16384),
  issued            timestamptz NOT NULL,
  not_after         timestamptz NOT NULL,
  state             text        NOT NULL CHECK (state IN ('open', 'ordered', 'void')),
  reason            text        CHECK (reason ~ '^[a-z_]{{1,40}}$'),
  merge_request_id  uuid,
  created_by        uuid        NOT NULL,
  created_at        timestamptz NOT NULL,
  updated_at        timestamptz NOT NULL,
  CHECK ((state = 'ordered') = (merge_request_id IS NOT NULL)),
  CHECK ((state = 'void') = (reason IS NOT NULL)),
  UNIQUE (wg_id, request_id)
);
CREATE INDEX release_request_number ON hub.release_request (wg_id, number, created_at DESC, id DESC);
CREATE UNIQUE INDEX release_request_merge ON hub.release_request (merge_request_id) WHERE merge_request_id IS NOT NULL;
-- the open requests the job `release.facts` checks against the observed facts every pass (`release.stale.sweep`)
CREATE INDEX release_request_open ON hub.release_request (id) WHERE state = 'open';

CREATE TABLE hub.release_approval (
  id             uuid        PRIMARY KEY,
  release_id     uuid        NOT NULL REFERENCES hub.release_request (id),
  org_id         uuid        NOT NULL,
  wg_id          uuid        NOT NULL,
  person_id      uuid        NOT NULL,
  credential_id  bytea       NOT NULL CHECK (octet_length(credential_id) BETWEEN 1 AND 1023),
  fingerprint    text        NOT NULL CHECK (fingerprint ~ '^SHA256:[A-Za-z0-9+/]{{43}}$'),
  signature      text        NOT NULL CHECK (octet_length(signature) BETWEEN 1 AND 16384),
  at             timestamptz NOT NULL,
  UNIQUE (release_id, fingerprint)
);

CREATE TABLE hub.release_fact (
  org_id       uuid        NOT NULL,
  number       integer     NOT NULL CHECK (number > 0),
  head_sha     text        CHECK (head_sha ~ '^[0-9a-f]{{40}}$'),
  main_sha     text        CHECK (main_sha ~ '^[0-9a-f]{{40}}$'),
  merge_sha    text        CHECK (merge_sha ~ '^[0-9a-f]{{40}}$'),
  parent_base  text        CHECK (parent_base ~ '^[0-9a-f]{{40}}$'),
  parent_head  text        CHECK (parent_head ~ '^[0-9a-f]{{40}}$'),
  tree         text        CHECK (tree ~ '^[0-9a-f]{{40}}$'),
  read_at      timestamptz,
  read_error   text        CHECK (read_error ~ '^[a-z0-9_]{{1,64}}$'),
  error_at     timestamptz,
  PRIMARY KEY (org_id, number),
  CHECK ((read_error IS NULL) = (error_at IS NULL)),
  CHECK ((merge_sha IS NULL) = (tree IS NULL) AND (merge_sha IS NULL) = (parent_base IS NULL)
         AND (merge_sha IS NULL) = (parent_head IS NULL))
);

ALTER TABLE hub.merge_request DROP CONSTRAINT merge_request_origin_check;
ALTER TABLE hub.merge_request ADD CONSTRAINT merge_request_origin_check
  CHECK (origin IN ('api', 'auto_merge', 'merge_order', 'coordinator', 'release'));
ALTER TABLE hub.merge_request DROP CONSTRAINT merge_request_check1;
ALTER TABLE hub.merge_request ADD CONSTRAINT merge_request_check1
  CHECK (actor_kind <> 'user' OR (grant_id IS NOT NULL AND origin IN ('api', 'release')));

CREATE TRIGGER release_request_history AFTER UPDATE OR DELETE ON hub.release_request
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('wg', 'wg_id', 'id', '', '', '');
CREATE TRIGGER release_approval_no_change BEFORE UPDATE OR DELETE ON hub.release_approval
  FOR EACH ROW EXECUTE FUNCTION hub.refuse_change();
CREATE TRIGGER release_approval_no_truncate BEFORE TRUNCATE ON hub.release_approval
  FOR EACH STATEMENT EXECUTE FUNCTION hub.refuse_change();
ALTER TABLE hub.release_approval ENABLE ALWAYS TRIGGER release_approval_no_change;
ALTER TABLE hub.release_approval ENABLE ALWAYS TRIGGER release_approval_no_truncate;
CREATE TRIGGER release_fact_history AFTER UPDATE OR DELETE ON hub.release_fact
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('org', 'org_id', 'org_id,number', '', '', '', 'read_at,error_at');

REVOKE ALL ON hub.release_request, hub.release_approval, hub.release_fact FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.release_request, hub.release_fact TO {writer};
GRANT SELECT, INSERT ON hub.release_approval TO {writer};
