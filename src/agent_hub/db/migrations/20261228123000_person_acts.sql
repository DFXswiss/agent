-- 20261228123000_person_acts: what a person does on GitHub through their own account (ADR-3726)
-- requires: 20261224102037_release_review
-- requires: 20261224121328_pull_record_pull_merge
-- requires: 20261221230824_core_pull_node_id
--
-- `person_act` is one act of a person on GitHub: a merge, Ready, an approval, a close, a reopening, a re-run or a start
-- of a workflow, written by the central executor with that person's own connected account (device request
-- `github.person_act`), or `rollout`, the approval of a release that was merged on GitHub, which writes nothing there.
-- `passed_over` names every condition of the platform the person confirmed to pass over, `role` and `role_read_at` the
-- right GitHub gives the account as the hub read it (a rollout under a merge grant needs none). `written_at` is set before the one write, `outcome` once after it.
--
-- `github_account` is the GitHub account of a person: named by the person's client, which reads it from the sealed
-- record, and confirmed (`confirmed_at`) by the central executor, which opens that record. `github_right` is the right
-- GitHub gives such an account in a repository, read by the job `personacts.rights`.
--
-- `merge_request.person_act` marks a merge the person's own account writes: the merge executor never claims it, and it
-- needs no merge grant. The previous hub code claims none of them either: it refuses a request without a grant.
--
-- The hub deletes no row (rule E-66). Additive: the previous hub code neither reads nor writes the tables, and the new
-- constraints admit every row it writes.

ALTER TABLE hub.device_request DROP CONSTRAINT device_request_kind_check;
ALTER TABLE hub.device_request ADD CONSTRAINT device_request_kind_check
  CHECK (kind IN ('github.connect', 'claude.login', 'credential.check', 'mailbox.check', 'github.pull_status',
    'vnc.open', 'mac.restore', 'process.profile', 'terminal.attach', 'telegram.link', 'model.check', 'model.login',
    'program.login', 'github.release_review', 'github.person_act'));

CREATE TABLE hub.person_act (
  id            uuid        PRIMARY KEY,
  request_id    uuid        UNIQUE,
  org_id        uuid        NOT NULL,
  person_id     uuid        NOT NULL,
  account_id    bigint      CHECK (account_id > 0),
  act           text        NOT NULL CHECK (act IN ('merge', 'ready', 'approve', 'close', 'reopen', 'rerun', 'dispatch',
                              'rollout')),
  repo          text        NOT NULL CHECK (repo ~ '^[a-z0-9_.-]{{1,100}}/[a-z0-9_.-]{{1,100}}$'),
  number        integer     CHECK (number > 0),
  base          text        CHECK (octet_length(base) BETWEEN 1 AND 255),
  head_sha      text        CHECK (head_sha ~ '^([0-9a-f]{{40}}|[0-9a-f]{{64}})$'),
  method        text        CHECK (method IN ('merge', 'squash', 'rebase')),
  node_id       text        CHECK (node_id ~ '^[A-Za-z0-9_=+/-]{{1,128}}$'),
  run_id        bigint      CHECK (run_id > 0),
  workflow      text        CHECK (workflow ~ '^[A-Za-z0-9._-]{{1,95}}\.ya?ml$'),
  branch        text        CHECK (octet_length(branch) BETWEEN 1 AND 255),
  passed_over   text[]      NOT NULL CHECK (cardinality(passed_over) <= 80),
  role          text        CHECK (role IN ('none', 'read', 'triage', 'write', 'maintain', 'admin')),
  role_read_at  timestamptz,
  release_id    uuid        REFERENCES hub.release_request (id),
  created_at    timestamptz NOT NULL,
  written_at    timestamptz,
  outcome       text        CHECK (outcome IN ('done', 'act_not_connected', 'act_no_access', 'act_refused', 'act_stale',
                              'act_invalid', 'act_unclear')),
  outcome_at    timestamptz,
  CHECK ((request_id IS NULL) = (act = 'rollout')),
  CHECK ((role IS NULL) = (role_read_at IS NULL)),
  CHECK (act = 'rollout' OR (account_id IS NOT NULL AND role IS NOT NULL)),
  CHECK ((method IS NOT NULL) = (act = 'merge')),
  CHECK ((run_id IS NOT NULL) = (act = 'rerun')),
  CHECK ((workflow IS NOT NULL AND branch IS NOT NULL) = (act = 'dispatch')),
  CHECK (act IN ('rerun', 'dispatch') OR (number IS NOT NULL AND base IS NOT NULL AND head_sha IS NOT NULL)),
  CHECK ((outcome IS NULL) = (outcome_at IS NULL))
);
CREATE INDEX person_act_pull ON hub.person_act (org_id, repo, number, created_at DESC, id DESC);

CREATE TRIGGER person_act_history AFTER UPDATE OR DELETE ON hub.person_act
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('org', 'org_id', 'id', '', '', '');

CREATE TABLE hub.github_account (
  user_id       uuid        PRIMARY KEY,
  account_id    bigint      NOT NULL CHECK (account_id > 0),
  named_at      timestamptz NOT NULL,
  confirmed_at  timestamptz
);
CREATE INDEX github_account_number ON hub.github_account (account_id);

CREATE TRIGGER github_account_history AFTER UPDATE OR DELETE ON hub.github_account
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('user', 'user_id', 'user_id', '', '', '');

CREATE TABLE hub.github_right (
  repo_id     uuid        NOT NULL REFERENCES hub.core_repo (id),
  account_id  bigint      NOT NULL CHECK (account_id > 0),
  org_id      uuid        NOT NULL,
  role        text        NOT NULL CHECK (role IN ('none', 'read', 'triage', 'write', 'maintain', 'admin')),
  read_at     timestamptz NOT NULL,
  PRIMARY KEY (repo_id, account_id)
);

CREATE TRIGGER github_right_history AFTER UPDATE OR DELETE ON hub.github_right
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('org', 'org_id', 'repo_id,account_id', '', '', '', 'read_at');

-- no foreign key: `person_act` names the release request, which names its merge request, so one would close a circle
-- no restore could load table by table
ALTER TABLE hub.merge_request ADD COLUMN person_act uuid;
ALTER TABLE hub.merge_request DROP CONSTRAINT merge_request_check1;
ALTER TABLE hub.merge_request ADD CONSTRAINT merge_request_check1
  CHECK (actor_kind <> 'user' OR ((grant_id IS NOT NULL OR person_act IS NOT NULL) AND origin IN ('api', 'release')));
CREATE INDEX merge_request_person_act ON hub.merge_request (person_act) WHERE person_act IS NOT NULL AND state = 'queued';

REVOKE ALL ON hub.person_act, hub.github_account, hub.github_right FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.person_act, hub.github_account, hub.github_right TO {writer};
