-- 20261228164500_person_acts_any_repository: a person's act on GitHub in every repository, also asked for by an agent
-- requires: 20261228123000_person_acts
-- requires: 20261219174500_step_confirmation
--
-- `person_pull` is a pull request a person named in a repository the hub does not keep: the hub reads it once each
-- time it is asked for (`asked_at`), in the background, together with the role GitHub gives the person's account there.
-- `outcome` says what came of the read that began at `read_at`: `read` with the facts, `unknown` (GitHub shows no such
-- pull request to the hub, or the account has no right in a private repository) or `unread` (no answer, or nobody read
-- it in time). Each row is one person's own, read for one account (`account_id`), and only while that account is proven
-- the person's. `waiting`, `stale` and `acts` are what the page shows, stored by the job that reads (rule E-101): a
-- read is awaited, the right is too old to count, and each act with its refusal and its conditions, judged with
-- `frozen`. `methods` are the merge methods GitHub allows there, null while they are not known, and `method` the one
-- proposed.
--
-- `github_account.proven_account` is the account GitHub itself named for the person's own token to the central
-- executor; the account counts as confirmed only while it is that one. A row from before has none.
--
-- `step_confirmation.act` is the act of a person an agent asks for, in plain words for the person who confirms it, and
-- `envelope` the device request the person's own browser sealed and signed for exactly that act with the confirmation.
--
-- `person_act.failed_only` marks a re-run of the failed jobs alone.
--
-- A re-run in a repository the hub does not keep names no role: the hub reads none there, and GitHub judges it.
--
-- The hub deletes no row (rule E-66). Additive: the previous hub code neither reads nor writes the table and the
-- columns.

CREATE TABLE hub.person_pull (
  person_id   uuid        NOT NULL,
  org_id      uuid        NOT NULL,
  repo        text        NOT NULL CHECK (repo ~ '^[a-z0-9_.-]{{1,100}}/[a-z0-9_.-]{{1,100}}$'),
  number      integer     NOT NULL CHECK (number > 0),
  asked_at    timestamptz NOT NULL,
  read_at     timestamptz,
  outcome     text        CHECK (outcome IN ('read', 'unknown', 'unread')),
  account_id  bigint      CHECK (account_id > 0),
  role        text        CHECK (role IN ('none', 'read', 'triage', 'write', 'maintain', 'admin')),
  state       text        CHECK (state IN ('open', 'closed', 'merged')),
  draft       boolean,
  base        text        CHECK (octet_length(base) BETWEEN 1 AND 255),
  head        text        CHECK (octet_length(head) BETWEEN 1 AND 255),
  head_sha    text        CHECK (head_sha ~ '^([0-9a-f]{{40}}|[0-9a-f]{{64}})$'),
  node_id     text        CHECK (node_id ~ '^[A-Za-z0-9_=+/-]{{1,128}}$'),
  conflict    boolean,
  word        text        CHECK (word ~ '^[a-z_]{{1,40}}$'),
  author_id   bigint,
  waiting     boolean     NOT NULL DEFAULT true,
  stale       boolean     NOT NULL DEFAULT false,
  frozen      boolean,
  methods     text[]      CHECK (methods <@ ARRAY['merge', 'squash', 'rebase'] AND cardinality(methods) > 0),
  method      text,
  acts        jsonb       CHECK (jsonb_typeof(acts) = 'array'),
  PRIMARY KEY (person_id, org_id, repo, number),
  CHECK ((read_at IS NULL) = (outcome IS NULL) OR outcome = 'unread'),
  CHECK ((role IS NULL) OR (account_id IS NOT NULL)),
  CHECK (CASE WHEN methods IS NULL THEN method IS NULL ELSE method IS NOT NULL AND method = ANY (methods) END),
  CHECK ((outcome IS NOT DISTINCT FROM 'read') = (state IS NOT NULL AND draft IS NOT NULL AND base IS NOT NULL
    AND head IS NOT NULL AND head_sha IS NOT NULL AND node_id IS NOT NULL AND conflict IS NOT NULL
    AND frozen IS NOT NULL AND acts IS NOT NULL AND account_id IS NOT NULL))
);
-- the pull requests that wait for a read, the one asked for longest ago first, page by page
CREATE INDEX person_pull_due ON hub.person_pull (asked_at, person_id, org_id, repo, number) WHERE waiting;
-- the pull requests whose stored acts still count, the oldest read first
CREATE INDEX person_pull_counts ON hub.person_pull (read_at) WHERE outcome = 'read' AND NOT stale;

CREATE TRIGGER person_pull_history AFTER UPDATE OR DELETE ON hub.person_pull
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('org', 'org_id', 'person_id,org_id,repo,number', '', '', '',
    'asked_at,read_at,waiting');

ALTER TABLE hub.person_act ADD COLUMN failed_only boolean;
ALTER TABLE hub.person_act ADD CONSTRAINT person_act_failed_only CHECK (failed_only IS NOT TRUE OR act = 'rerun');
ALTER TABLE hub.person_act DROP CONSTRAINT person_act_check2;
ALTER TABLE hub.person_act ADD CONSTRAINT person_act_right
  CHECK (act = 'rollout' OR (account_id IS NOT NULL AND (role IS NOT NULL OR act = 'rerun')));

ALTER TABLE hub.github_account ADD COLUMN proven_account bigint CHECK (proven_account > 0);

ALTER TABLE hub.step_confirmation ADD COLUMN act jsonb;
ALTER TABLE hub.step_confirmation ADD COLUMN envelope jsonb;
ALTER TABLE hub.step_confirmation ADD CONSTRAINT step_confirmation_act
  CHECK (act IS NULL OR jsonb_typeof(act) = 'object');
ALTER TABLE hub.step_confirmation ADD CONSTRAINT step_confirmation_envelope
  CHECK (envelope IS NULL OR (jsonb_typeof(envelope) = 'object' AND act IS NOT NULL
    AND outcome IS NOT DISTINCT FROM 'confirmed'));

REVOKE ALL ON hub.person_pull FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.person_pull TO {writer};
