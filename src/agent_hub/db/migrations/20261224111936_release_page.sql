-- 20261224111936_release_page: what the release page shows of a release pull request and the logged exceptions for its red checks (ADR-1821)
-- requires: 20261219170459_release_approvals
--
-- `release_overview` is the hub's background read of what one release pull request `staging` -> `main` of
-- `dfxswiss/agent` brings, for exactly one pair of its head and the head of `main` (ADR-1821 section 12): the numbers of
-- the pull requests it contains (`contained`, the newest first and at most 1000; `contained_total` all of them), the migrations
-- `main` does not have yet by series (`migrations`, names only) and the names of the feature switches whose production
-- value goes on with it (`switches`). It holds no code and no title: titles come from `hub.core_pull`. A failed read
-- keeps its code (`read_error`). `required` are the names of the checks GitHub itself requires on `main` (its rulesets and
-- its classic branch protection) and `approvals_required` how many approving reviews its rulesets ask for, with the time
-- they were read (`rules_read_at`), whatever the pair; a failed read of them keeps its code (`rules_error`).
-- Overwritten by the job `release.overview`; the four times are bump columns.
--
-- `release_exception` is an admin's deliberate exception for the checks of exactly one head that did not pass, given with
-- exactly one verified passkey approval and written in its transaction: the approval, the release request, the person,
-- the head, the checks the hub held as not passed then (`checks`, each `name` and `state`), and what justified it: the
-- person's role in the organization (`role`) and the read of GitHub's rules (`rules_read_at`). Append-only.
--
-- The hub deletes no row (rule E-66). Additive: the previous hub code neither reads nor writes the new tables.

CREATE TABLE hub.release_overview (
  org_id       uuid        NOT NULL,
  number       integer     NOT NULL CHECK (number > 0),
  head_sha     text        CHECK (head_sha ~ '^[0-9a-f]{{40}}$'),
  base_sha     text        CHECK (base_sha ~ '^[0-9a-f]{{40}}$'),
  contained        integer[]  CHECK (cardinality(contained) <= 1000),
  contained_total  integer    CHECK (contained_total >= cardinality(contained)),
  migrations   jsonb       CHECK (jsonb_typeof(migrations) = 'object'),
  switches     text[],
  read_at      timestamptz,
  read_error   text        CHECK (read_error ~ '^[a-z0-9_]{{1,64}}$'),
  error_at     timestamptz,
  required       text[],
  approvals_required integer CHECK (approvals_required >= 0),
  rules_read_at  timestamptz,
  rules_error    text      CHECK (rules_error ~ '^[a-z0-9_]{{1,64}}$'),
  rules_error_at timestamptz,
  PRIMARY KEY (org_id, number),
  CHECK ((read_error IS NULL) = (error_at IS NULL)),
  CHECK ((required IS NULL) = (rules_read_at IS NULL) AND (required IS NULL) = (approvals_required IS NULL)),
  CHECK ((rules_error IS NULL) = (rules_error_at IS NULL)),
  CHECK ((head_sha IS NULL) = (base_sha IS NULL) AND (head_sha IS NULL) = (contained IS NULL)
         AND (head_sha IS NULL) = (contained_total IS NULL) AND (head_sha IS NULL) = (migrations IS NULL)
         AND (head_sha IS NULL) = (switches IS NULL) AND (head_sha IS NULL) = (read_at IS NULL))
);

CREATE TABLE hub.release_exception (
  id           uuid        PRIMARY KEY,
  approval_id  uuid        NOT NULL UNIQUE REFERENCES hub.release_approval (id),
  release_id   uuid        NOT NULL REFERENCES hub.release_request (id),
  org_id       uuid        NOT NULL,
  wg_id        uuid        NOT NULL,
  person_id    uuid        NOT NULL,
  number       integer     NOT NULL CHECK (number > 0),
  head         text        NOT NULL CHECK (head ~ '^[0-9a-f]{{40}}$'),
  checks       jsonb       NOT NULL CHECK (jsonb_typeof(checks) = 'array' AND jsonb_array_length(checks) BETWEEN 1 AND 50),
  role         text        NOT NULL CHECK (role = 'admin'),
  rules_read_at timestamptz NOT NULL,
  at           timestamptz NOT NULL
);
CREATE INDEX release_exception_release ON hub.release_exception (release_id);

CREATE TRIGGER release_overview_history AFTER UPDATE OR DELETE ON hub.release_overview
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('org', 'org_id', 'org_id,number', '', '', '', 'read_at,error_at,rules_read_at,rules_error_at');
CREATE TRIGGER release_exception_no_change BEFORE UPDATE OR DELETE ON hub.release_exception
  FOR EACH ROW EXECUTE FUNCTION hub.refuse_change();
CREATE TRIGGER release_exception_no_truncate BEFORE TRUNCATE ON hub.release_exception
  FOR EACH STATEMENT EXECUTE FUNCTION hub.refuse_change();
ALTER TABLE hub.release_exception ENABLE ALWAYS TRIGGER release_exception_no_change;
ALTER TABLE hub.release_exception ENABLE ALWAYS TRIGGER release_exception_no_truncate;

REVOKE ALL ON hub.release_overview, hub.release_exception FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.release_overview TO {writer};
GRANT SELECT, INSERT ON hub.release_exception TO {writer};
