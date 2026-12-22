-- 20261222132748_e93_pull_decision: One stored decision per open pull request of a core repository, kept by the job evaluation.decide (KONZEPT E-93 points 5 and 6, ADR-1869 part 1)
-- requires: 20261215213012_core_pull_facts
--
-- `hub.core_pull_decision`: one row per pull request of a listed core repository, the assessment of its current head
-- with the merge executor's rules of the pull request (`agent_hub.mergepolicy.engine.inputs_of` and `assess`) and the
-- hub-wide gates of the executor's assessor that refuse every request (`agent_hub.evaluation.decide.gates`:
-- `assessment_unavailable`, `merge_criteria`), read only from the Agent DB (`hub.core_pull`, `hub.core_repo`,
-- `hub.core_pull_facts`). It does not cover the conditions of one merge request (its origin, the workgroup's own kept
-- constraints, grant, freeze and pin): a stored `merge` is no promise that a request would be merged (ADR-1869
-- section 3). The job `evaluation.decide`
-- (`agent_hub.evaluation`) writes it while the switch `e93_agent_db_authority` is on; off, nothing writes it and
-- nothing reads it. The row names the head it is for (`head_sha`, the reader's head of the pull request), the head the
-- kept facts named (`assessed_sha`, null when no fresh facts of the head were kept: missing data blocks, it never
-- triggers a read, E-93 point 4), the verdict (`verdict`, the words of `agent_hub.mergepolicy.contract.VERDICTS`, or
-- `ended` once the pull request is no longer open), every failing rule in the order of its stage (`blockers`, not only
-- the first), the policy version of the assessment (`rule_version`, `agent_hub.mergepolicy.engine.VERSION`, the
-- version the executor pins), the time of the assessment and the times of the facts and of the reader's newest change
-- it read. Codes and words only, no name, path or text (E-67).
--
-- The hub does not delete (E-66): the writer holds no DELETE, an overwritten row is kept by `hub.keep_row()`, and a
-- pass that changes nothing but the times keeps no version (bump columns). The job reads and writes by the primary key;
-- `core_pull_decision_live` serves its read of the decisions whose pull request ended.

CREATE TABLE hub.core_pull_decision (
  repo_id          uuid        NOT NULL REFERENCES hub.core_repo (id),
  number           integer     NOT NULL CHECK (number > 0),
  org_id           uuid        NOT NULL,
  head_sha         text        NOT NULL CHECK (head_sha ~ '^([0-9a-f]{{40}}|[0-9a-f]{{64}})$'),
  assessed_sha     text        CHECK (assessed_sha ~ '^([0-9a-f]{{40}}|[0-9a-f]{{64}})$'),
  verdict          text        NOT NULL CHECK (verdict IN ('merge', 'person', 'wait', 'blocked', 'unknown', 'ended')),
  blockers         text[]      NOT NULL DEFAULT '{{}}' CHECK (cardinality(blockers) <= 64),
  rule_version     text        NOT NULL CHECK (octet_length(rule_version) BETWEEN 1 AND 128),
  assessed_at      timestamptz NOT NULL,
  facts_built_at   timestamptz,
  source_changed_at  timestamptz,
  PRIMARY KEY (repo_id, number),
  CHECK (verdict <> 'merge' OR (assessed_sha IS NOT NULL AND assessed_sha = head_sha AND cardinality(blockers) = 0))
);

CREATE INDEX core_pull_decision_live ON hub.core_pull_decision (repo_id, number) WHERE verdict <> 'ended';

CREATE TRIGGER core_pull_decision_history AFTER UPDATE OR DELETE ON hub.core_pull_decision
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('org', 'org_id', 'repo_id,number', '', '', '',
    'assessed_at,facts_built_at,source_changed_at');

REVOKE ALL ON hub.core_pull_decision FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.core_pull_decision TO {writer};
