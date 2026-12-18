-- 20261218175158_pr_flow_intent: the intents the hub's pull request orchestration recorded in the shadow (ADR-1661 step 2), append-only
--
-- The job `prflow.shadow` (`agent_hub.prflow.jobs`) plans the intents of every open pull request of a coordinated core
-- repository with the pure planner `agent_hub.prflow.plan` and records each planned intent here once: the key of the
-- intent (`plan.intent_key`, the SHA-256 of the pull request, the head, the kind and the attempt) is unique per
-- organization, so a repeated pass, a restart or a second hub process records nothing twice. The planner reads its
-- recorded keys back as `plan.Done`.
--
-- `mode` is `shadow` only: a recorded intent is never carried out, and nothing reads this table to write on GitHub.
-- A later live stage adds its own mode in a migration of its own.
--
-- The row is metadata only (KONZEPT E-67, ADR-1137 section 8): the repository's row ID, the number, the head, the kind,
-- the key and the planner's words in `detail` (an explanation code, a reason code, `needs_person`, a route code) -
-- never a name of a person, a title, a path or a text. The writer may only read and insert; the row is never changed
-- or deleted (E-66), and `hub.keep_row()` keeps any change the owner makes.

CREATE TABLE hub.core_pull_intent (
  id           uuid        PRIMARY KEY,
  org_id       uuid        NOT NULL,
  repo_id      uuid        NOT NULL REFERENCES hub.core_repo (id),
  number       integer     NOT NULL CHECK (number > 0),
  head_sha     text        NOT NULL CHECK (head_sha ~ '^([0-9a-f]{{40}}|[0-9a-f]{{64}})$'),
  kind         text        NOT NULL CHECK (kind IN ('ci_cancel', 'draft_hold', 'status', 'review_1', 'review_2',
                             'fix_review', 'ci_dispatch', 'ci_recover', 'ci_rerun', 'fix_checks', 'conflict', 'ready',
                             'merge_request', 'ask')),
  key          text        NOT NULL CHECK (key ~ '^[0-9a-f]{{64}}$'),
  mode         text        NOT NULL CHECK (mode IN ('shadow')),
  detail       jsonb       NOT NULL CHECK (jsonb_typeof(detail) = 'object' AND octet_length(detail::text) <= 1024),
  recorded_at  timestamptz NOT NULL
);

CREATE UNIQUE INDEX core_pull_intent_key ON hub.core_pull_intent (org_id, key);
CREATE INDEX core_pull_intent_pull ON hub.core_pull_intent (repo_id, number, head_sha, recorded_at);

REVOKE ALL ON hub.core_pull_intent FROM PUBLIC;
GRANT SELECT, INSERT ON hub.core_pull_intent TO {writer};

CREATE TRIGGER core_pull_intent_history AFTER UPDATE OR DELETE ON hub.core_pull_intent
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('org', 'org_id', 'id', '', '', '');
