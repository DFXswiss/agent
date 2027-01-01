-- 20261231070500_core_branch_red: Since when a listed branch is red, why, and which heads it had (ADR-4679)
-- requires: 20261226090000_core_lists
-- requires: 20261228083000_merge_rule_verified_rows
--
-- The judge of the listed branches (`agent_hub.pulls.redbranch`) writes these rows from what the hub stores already.
-- `core_branch.light_state` is its last verdict on the branch, null until there is one; a head whose checks still run
-- leaves it as it is.
--
-- `core_branch_head` holds one row per head the hub saw on a listed branch: the head before it (`before_sha`, from a
-- plain push alone; null where the hub does not know it), the kinds of cause its last verdict named (`kinds`, null
-- until there is one, empty for a green head) and those it left open (`unsure`): no proof that the head was free of them;
-- `rows` is in both where it named rows of a list the hub could not read there.
-- `core_branch_red` is one red phase of a branch, open while `ended_at` is null; `core_branch_red_cause` is one cause of
-- it with its own begin and end, the red checks that named it, the commit that brought it and the last one without it.
-- `unjudged` counts the heads between those two that say nothing about it; `pulls` is null where the hub does not know
-- what lies between them, and `pulls_unnamed` counts the heads there whose pull request it does not know. Where no
-- commit brought the cause, `pulls` is empty, whether or not the hub knows a commit without it. `before_lists` says that
-- the checks named the cause on a head without the statuses of the lists (`lists_after_checks` below). `late_checks` are
-- the checks of a list that failed beside a cause `rows` and did not come with it.
--
-- `core_branch_rule` says what the check names of a repository mean, as a setting and no constant: the two commit
-- statuses that judge the lists of test runs and response times, the branches they are judged on, the checks that turn
-- red with them, the checks and workflows that judge something else than the branch, how long a run may stay without a
-- result, and whether the statuses of the lists are posted only after earlier steps of these checks passed
-- (`lists_after_checks`), so that such a status proves those steps. The row without an organization holds for every
-- organization that lists the repository, now or later; an organization's own row goes before it. Without a row every
-- failed check counts as itself.

ALTER TABLE hub.core_branch
  ADD COLUMN light_state text CHECK (light_state IN ('green', 'red')),
  ADD COLUMN light_since timestamptz,
  ADD CONSTRAINT core_branch_light CHECK ((light_state IS NULL) = (light_since IS NULL));

CREATE TABLE hub.core_branch_head (
  branch_id   uuid        NOT NULL REFERENCES hub.core_branch (id),
  org_id      uuid        NOT NULL,
  head_sha    text        NOT NULL CHECK (head_sha ~ '^([0-9a-f]{{40}}|[0-9a-f]{{64}})$'),
  before_sha  text        CHECK (before_sha ~ '^([0-9a-f]{{40}}|[0-9a-f]{{64}})$'),
  seen_at     timestamptz NOT NULL,
  kinds       text[]      CHECK (kinds <@ ARRAY['code', 'rows', 'infrastructure', 'unclear']),
  green_at    timestamptz,
  unsure      text[]      NOT NULL DEFAULT '{{}}' CHECK (unsure <@ ARRAY['code', 'rows', 'infrastructure', 'unclear']),
  PRIMARY KEY (branch_id, head_sha)
);

CREATE TABLE hub.core_branch_red (
  id         uuid        PRIMARY KEY,
  org_id     uuid        NOT NULL,
  branch_id  uuid        NOT NULL REFERENCES hub.core_branch (id),
  since      timestamptz NOT NULL,
  head_sha   text        NOT NULL CHECK (head_sha ~ '^([0-9a-f]{{40}}|[0-9a-f]{{64}})$'),
  checks     text[]      NOT NULL CHECK (cardinality(checks) <= 200),
  ended_at   timestamptz,
  green_sha  text        CHECK (green_sha ~ '^([0-9a-f]{{40}}|[0-9a-f]{{64}})$'),
  CHECK (green_sha IS NULL OR ended_at IS NOT NULL)
);
CREATE UNIQUE INDEX core_branch_red_open ON hub.core_branch_red (branch_id) WHERE ended_at IS NULL;

CREATE TABLE hub.core_branch_red_cause (
  id             uuid        PRIMARY KEY,
  org_id         uuid        NOT NULL,
  red_id         uuid        NOT NULL REFERENCES hub.core_branch_red (id),
  kind           text        NOT NULL CHECK (kind IN ('code', 'rows', 'infrastructure', 'unclear')),
  reason         text        NOT NULL CHECK (reason ~ '^[a-z][a-z_]{{0,63}}$'),
  since          timestamptz NOT NULL,
  ended_at       timestamptz,
  -- rows of the lists by their list and name, the first ones only; `entries_total` counts all of them
  entries        jsonb       NOT NULL CHECK (jsonb_typeof(entries) = 'array'),
  entries_total  integer     NOT NULL CHECK (entries_total >= 0),
  first_red_sha  text        CHECK (first_red_sha ~ '^([0-9a-f]{{40}}|[0-9a-f]{{64}})$'),
  last_good_sha  text        CHECK (last_good_sha ~ '^([0-9a-f]{{40}}|[0-9a-f]{{64}})$'),
  unjudged       integer     NOT NULL CHECK (unjudged >= 0),
  pulls          integer[]   CHECK (cardinality(pulls) <= 200),
  pulls_unnamed  integer     NOT NULL CHECK (pulls_unnamed >= 0),
  checks         text[]      NOT NULL DEFAULT '{{}}' CHECK (cardinality(checks) <= 200),
  before_lists   boolean     NOT NULL DEFAULT false,
  late_checks    text[]      NOT NULL DEFAULT '{{}}' CHECK (cardinality(late_checks) <= 200),
  -- pull requests are named only between two known commits
  CHECK (COALESCE(cardinality(pulls), 0) = 0 OR last_good_sha IS NOT NULL)
);
CREATE UNIQUE INDEX core_branch_red_cause_open ON hub.core_branch_red_cause (red_id, kind) WHERE ended_at IS NULL;

CREATE TABLE hub.core_branch_rule (
  id                  uuid        PRIMARY KEY,
  org_id              uuid,
  repo                text        NOT NULL CHECK (repo ~ '^[a-z0-9][a-z0-9-]{{0,38}}/[a-z0-9._-]{{1,100}}$'),
  tests_check         text        CHECK (octet_length(tests_check) BETWEEN 1 AND 255),
  times_check         text        CHECK (octet_length(times_check) BETWEEN 1 AND 255),
  list_branches       text[]      NOT NULL,
  carriers            text[]      NOT NULL,
  ignored_checks      text[]      NOT NULL DEFAULT '{{}}',
  stuck_minutes       integer     NOT NULL DEFAULT 120 CHECK (stuck_minutes BETWEEN 10 AND 1440),
  lists_after_checks  boolean     NOT NULL DEFAULT false,
  set_at              timestamptz NOT NULL,
  CONSTRAINT core_branch_rule_once UNIQUE NULLS NOT DISTINCT (repo, org_id)
);

CREATE TRIGGER core_branch_head_history AFTER UPDATE OR DELETE ON hub.core_branch_head
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('org', 'org_id', 'branch_id,head_sha', '', '', '');
CREATE TRIGGER core_branch_red_history AFTER UPDATE OR DELETE ON hub.core_branch_red
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('org', 'org_id', 'id', '', '', '');
CREATE TRIGGER core_branch_red_cause_history AFTER UPDATE OR DELETE ON hub.core_branch_red_cause
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('org', 'org_id', 'id', '', '', '');
-- updates only: the writer may not delete a rule, and the one delete there is, the restore of a backup replacing the row
-- below by the exported one (`TableRule.seeded`), changes no setting
CREATE TRIGGER core_branch_rule_history AFTER UPDATE ON hub.core_branch_rule
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('org', 'org_id', 'id', '', '', '');

REVOKE ALL ON hub.core_branch_head, hub.core_branch_red, hub.core_branch_red_cause, hub.core_branch_rule FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.core_branch_head, hub.core_branch_red, hub.core_branch_red_cause,
  hub.core_branch_rule TO {writer};

-- the checks of this platform's own repository as `.github/workflows/platform-pr-check.yml` names them; its lists are
-- judged by a check on develop alone, and that workflow posts both statuses only when lint, format and types passed. A
-- run of it started by hand posts its result, and that of these static checks, as two statuses more.
-- Four workflows judge no branch, each named with its job: the release gate and the check of a release's source, the
-- release automation (auto-release-pr.yaml) and the gate after a review (ci-after-review-1.yml), whose job stands on the
-- head of the default branch for every comment. `heavy results check run` only repeats the status its workflow posts; that
-- workflow has the name of the status and is not named here. ID and time are the migration's own, so every hub and every
-- backup holds the same row
INSERT INTO hub.core_branch_rule (id, repo, tests_check, times_check, list_branches, carriers, ignored_checks,
  lists_after_checks, set_at)
VALUES ('01a2cb00-0000-7000-8000-000000000001', 'dfxswiss/agent', 'heavy results check', 'response times check', ARRAY['develop'],
  ARRAY['check', 'light checks of develop', 'platform tests', 'platform-pr-check / check (workflow_dispatch)',
    'platform-static / static (workflow_dispatch)'],
  ARRAY['release gate', 'release gate run', 'release source branch', 'platform-release-source', 'Create Release PR',
    'Auto Release PR', 'dispatch light checks', 'ci after review 1', 'heavy results check run'],
  true, TIMESTAMPTZ '2026-12-31 07:05:00+00');
