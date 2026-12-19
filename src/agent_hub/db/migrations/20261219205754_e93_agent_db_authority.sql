-- 20261219200000_e93_agent_db_authority: E-93 per-head decision table, periodic full evaluation tracking and
-- starvation metrics (KONZEPT E-93, ADR-1137 section 4, ADR-1316 P5)
-- requires: 20261215213012_core_pull_facts
-- requires: 20261215194512_auto_merge_read_reasons
--
-- E-93: only the central background synchronizer reads GitHub; the Agent database is the sole authoritative source of
-- GitHub facts for every consumer. This migration adds the tables that make the Agent DB the single source:
--
-- 1. `hub.core_pull_decision`: one persisted, consistent decision per pull request head with the rule version, every
--    blocker and the assessment time. Every consumer reads this one row; no consumer reads GitHub.
-- 2. `hub.core_repo_evaluation`: the periodic full evaluation of all open pull requests of a repository (point 5 of
--    E-93): when the last full evaluation ran, how many candidates were assessed, how many passed, and when the
--    evaluation became stale.
-- 3. `hub.core_pull_starvation`: starvation tracking per pull request (point 8 of E-93): how many evaluation passes
--    since the last change, whether the pull request is starved (no pass in over 600 s while 108 or more candidates
--    compete and only 5 older ones pass each round).
-- 4. Feature switch `e93_agent_db_authority` in `hub.features` (the table is created by an earlier migration; this
--    migration adds the row).
--
-- The hub does not delete (E-66): the grants hold no DELETE. `hub.keep_row()` keeps every overwritten row.
-- Row IDs are UUIDv7.

-- 1. One decision per head: the hub's authoritative assessment of a pull request head.
CREATE TABLE hub.core_pull_decision (
  repo_id            uuid        NOT NULL REFERENCES hub.core_repo (id),
  number             integer     NOT NULL CHECK (number > 0),
  org_id             uuid        NOT NULL,
  -- the head this decision is for; null when no head was ever assessed
  head_sha           text        CHECK (head_sha ~ '^([0-9a-f]{40}|[0-9a-f]{64})$'),
  -- the status: the outcome of the decision, one per pull request
  status             text        NOT NULL DEFAULT 'unassessed'
                     CHECK (status IN ('unassessed', 'blocked', 'merge_allowed', 'merged', 'closed', 'stale')),
  -- the version of the rules that produced this decision (the migration ID or commit of the rule source)
  rule_version       text        NOT NULL DEFAULT '' CHECK (octet_length(rule_version) <= 256),
  -- every blocker, as a JSON array of {code, detail} objects; empty when status is merge_allowed
  blockers           jsonb       NOT NULL DEFAULT '[]' CHECK (jsonb_typeof(blockers) = 'array'),
  -- the time of the assessment
  assessed_at        timestamptz NOT NULL,
  -- the facts this decision read: the `source_read_at` of `hub.core_pull_facts` or `hub.core_pull.read_at`
  facts_read_at      timestamptz,
  -- whether the decision is current for the head: false once the head moved or facts aged
  current            boolean     NOT NULL DEFAULT false,
  PRIMARY KEY (repo_id, number)
);

CREATE INDEX core_pull_decision_status ON hub.core_pull_decision (status, assessed_at);

CREATE TRIGGER core_pull_decision_history AFTER UPDATE OR DELETE ON hub.core_pull_decision
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('org', 'org_id', 'repo_id,number', '', '', '', 'assessed_at');

-- 2. Periodic full evaluation tracking per repository: when the last full pass ran.
CREATE TABLE hub.core_repo_evaluation (
  repo_id            uuid        NOT NULL REFERENCES hub.core_repo (id),
  org_id             uuid        NOT NULL,
  -- the last pass: when it started
  last_pass_at       timestamptz,
  -- the last pass: how many open pull requests were candidates
  candidates         integer     NOT NULL DEFAULT 0 CHECK (candidates >= 0),
  -- the last pass: how many were assessed in this pass (at most 5 older ones per round)
  assessed           integer     NOT NULL DEFAULT 0 CHECK (assessed >= 0),
  -- the last pass: whether every candidate was assessed (the pass completed)
  complete           boolean     NOT NULL DEFAULT false,
  -- when the evaluation became stale (no pass in EVALUATION_STALE_SECONDS)
  stale_at           timestamptz,
  PRIMARY KEY (repo_id)
);

CREATE TRIGGER core_repo_evaluation_history AFTER UPDATE OR DELETE ON hub.core_repo_evaluation
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('org', 'org_id', 'repo_id', '', '', '', 'last_pass_at');

-- 3. Starvation tracking per pull request.
CREATE TABLE hub.core_pull_starvation (
  repo_id            uuid        NOT NULL REFERENCES hub.core_repo (id),
  number             integer     NOT NULL CHECK (number > 0),
  org_id             uuid        NOT NULL,
  -- how many evaluation passes since the PR last changed (a new head, a comment, a check)
  passes_since_change integer    NOT NULL DEFAULT 0 CHECK (passes_since_change >= 0),
  -- the last time this PR passed evaluation (was included in a pass's assessed set)
  last_assessed_at   timestamptz,
  -- whether this PR is currently starved (stale after EVALUATION_STALE_SECONDS without assessment)
  starved            boolean     NOT NULL DEFAULT false,
  -- when starvation began (first pass that skipped this PR while stale)
  starved_since      timestamptz,
  PRIMARY KEY (repo_id, number)
);

CREATE TRIGGER core_pull_starvation_history AFTER UPDATE OR DELETE ON hub.core_pull_starvation
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('org', 'org_id', 'repo_id,number', '', '', '', 'last_assessed_at');

-- 4. The evaluation event log: one row per pass per pull request (for audit, not for decisions).
CREATE TABLE hub.core_pull_evaluation (
  id                 uuid        PRIMARY KEY,
  org_id             uuid        NOT NULL,
  repo_id            uuid        NOT NULL REFERENCES hub.core_repo (id),
  number             integer     NOT NULL CHECK (number > 0),
  pass_at            timestamptz NOT NULL,
  head_sha           text        CHECK (head_sha ~ '^([0-9a-f]{40}|[0-9a-f]{64})$'),
  status_before      text        NOT NULL CHECK (octet_length(status_before) <= 64),
  status_after       text        NOT NULL CHECK (octet_length(status_after) <= 64),
  blockers_before    jsonb       NOT NULL DEFAULT '[]' CHECK (jsonb_typeof(blockers_before) = 'array'),
  blockers_after     jsonb       NOT NULL DEFAULT '[]' CHECK (jsonb_typeof(blockers_after) = 'array')
);

CREATE INDEX core_pull_evaluation_at ON hub.core_pull_evaluation (pass_at, id);
CREATE INDEX core_pull_evaluation_pull ON hub.core_pull_evaluation (repo_id, number, pass_at);

CREATE TRIGGER core_pull_evaluation_no_change BEFORE UPDATE OR DELETE ON hub.core_pull_evaluation
  FOR EACH ROW EXECUTE FUNCTION hub.refuse_change();
CREATE TRIGGER core_pull_evaluation_no_truncate BEFORE TRUNCATE ON hub.core_pull_evaluation
  FOR EACH STATEMENT EXECUTE FUNCTION hub.refuse_change();
ALTER TABLE hub.core_pull_evaluation ENABLE ALWAYS TRIGGER core_pull_evaluation_no_change;
ALTER TABLE hub.core_pull_evaluation ENABLE ALWAYS TRIGGER core_pull_evaluation_no_truncate;

REVOKE ALL ON hub.core_pull_decision, hub.core_repo_evaluation, hub.core_pull_starvation,
  hub.core_pull_evaluation FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.core_pull_decision, hub.core_repo_evaluation, hub.core_pull_starvation
  TO {writer};
GRANT SELECT, INSERT ON hub.core_pull_evaluation TO {writer};

-- Constants for E-93 starvation: 108 candidates, old 5/pass, stale after 600 seconds.
COMMENT ON TABLE hub.core_pull_decision IS 'E-93: one authoritative decision per pull request head';
COMMENT ON TABLE hub.core_repo_evaluation IS 'E-93: periodic full evaluation tracking per repository';
COMMENT ON TABLE hub.core_pull_starvation IS 'E-93: starvation tracking per pull request';
COMMENT ON TABLE hub.core_pull_evaluation IS 'E-93: evaluation event log (audit trail)';