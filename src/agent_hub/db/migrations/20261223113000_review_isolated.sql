-- 20261223113000_review_isolated: the isolated review task of Review 2 and the consent that lets it run (ADR-1882)
-- requires: 20261221084416_session_combination
--
-- ADR-1882 as amended on 2026-12-23: a task that may not start the reviewer of the preferred Review 2 model itself -
-- it read production logs (ADR-775 section 3), neither its organization nor its owner holds a record of the family, or
-- no device takes the reviewer - gets that Review 2 from an isolated review task the hub captures
-- (`agent_hub.reviewisolated`). The isolated task receives only the pull request: its repository (`repo_id` of
-- `hub.core_repo`), number, head and base and the model; never the parent's prompt, context or files.
--
-- `hub.review_isolated`: one row per pull request, head and model (the unique index `review_isolated_head`), written
-- when the hub refused or could not place such a reviewer (`ordered`), then decided by the job
-- `reviewisolated.sweep`: `started` with the isolated task and its access - the organization's record of the family
-- (`access` `org`), else the parent owner's own record for the owner's own task (`owner`), else the recorded consent
-- of a person of the organization who holds an own record (`consent`, `access_person`) -, `refused` with `credential_missing` or `no_device` while neither exists (decided again by the
-- next pass), or `ended` with its outcome. The isolated task's session gets the hub's prompt once (`prompt_at`), and
-- the parent's session is told the isolated task's ID or the refusal and the end (`told_at`, `end_told_at`).
--
-- `hub.review_consent`: the recorded, revocable consent of a person of an organization that the isolated review tasks
-- of the organization run on the person's own record of a family. Given and revoked by the person only (`PUT`,
-- `DELETE /v1/orgs/{org}/review-consent`), audited `review.consent`; a revocation sets `revoked_at` and keeps the row
-- (rule E-66).
--
-- Both tables are new and additive: the previous hub code starts on this schema and never reads them. They hold IDs,
-- a head, names of a family, model and program, states and times, no personal data beyond IDs; the hub deletes no row.

CREATE TABLE hub.review_isolated (
  id                uuid        PRIMARY KEY,
  org_id            uuid        NOT NULL REFERENCES hub.org (id),
  wg_id             uuid        NOT NULL,  -- no foreign key: the org log's projection rebuilds hub.wg
  parent_task_id    uuid        NOT NULL REFERENCES hub.task (id),
  parent_session_id uuid        NOT NULL REFERENCES hub.session (id),
  repo_id           uuid        NOT NULL REFERENCES hub.core_repo (id),
  number            integer     NOT NULL CHECK (number BETWEEN 1 AND 2147483647),
  head_sha          text        NOT NULL CHECK (head_sha ~ '^([0-9a-f]{{40}}|[0-9a-f]{{64}})$'),
  base              text        NOT NULL CHECK (char_length(base) BETWEEN 1 AND 255),
  model_id          text        NOT NULL CHECK (model_id ~ '^[a-z0-9][a-z0-9.-]{{0,63}}$'),
  agent_program     text        NOT NULL,
  reason            text        NOT NULL CHECK (reason IN ('logs_read', 'credential_missing', 'no_device')),
  state             text        NOT NULL CHECK (state IN ('ordered', 'started', 'refused', 'ended')),
  refusal           text        NULL CHECK (refusal IN ('credential_missing', 'no_device')),
  access            text        NULL CHECK (access IN ('org', 'owner', 'consent')),
  access_person     uuid        NULL REFERENCES hub.principal (id),
  task_id           uuid        NULL REFERENCES hub.task (id),
  outcome           text        NULL CHECK (outcome IN ('posted', 'head_moved', 'session_ended', 'pull_closed')),
  ordered_at        timestamptz NOT NULL,
  decided_at        timestamptz NULL,
  started_at        timestamptz NULL,
  ended_at          timestamptz NULL,
  prompt_at         timestamptz NULL,
  told_at           timestamptz NULL,
  end_told_at       timestamptz NULL,
  CONSTRAINT review_isolated_started CHECK (state <> 'started' OR task_id IS NOT NULL),
  CONSTRAINT review_isolated_ended CHECK ((state = 'ended') = (outcome IS NOT NULL)),
  CONSTRAINT review_isolated_refused CHECK ((state = 'refused') = (refusal IS NOT NULL)),
  CONSTRAINT review_isolated_consent CHECK ((access = 'consent') = (access_person IS NOT NULL))
);

-- one isolated review per pull request, head and model
CREATE UNIQUE INDEX review_isolated_head ON hub.review_isolated (repo_id, number, head_sha, model_id);
-- the open rows the job decides, the oldest first
CREATE INDEX review_isolated_open ON hub.review_isolated (ordered_at, id) WHERE state IN ('ordered', 'refused', 'started');
-- the row of an isolated task (its sessions' scope, the consent's access person, the notices)
CREATE UNIQUE INDEX review_isolated_task ON hub.review_isolated (task_id) WHERE task_id IS NOT NULL;
-- the notices to the parent's session that are not told yet
CREATE INDEX review_isolated_parent ON hub.review_isolated (parent_session_id)
  WHERE (state IN ('started', 'refused') AND told_at IS NULL) OR (state = 'ended' AND end_told_at IS NULL);
-- the prompts of started isolated tasks that are not delivered yet
CREATE INDEX review_isolated_prompt ON hub.review_isolated (task_id) WHERE state = 'started' AND prompt_at IS NULL;

REVOKE ALL ON hub.review_isolated FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.review_isolated TO {writer};

CREATE TRIGGER review_isolated_history AFTER UPDATE OR DELETE ON hub.review_isolated
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('org', 'org_id', 'id', '', '', '');

CREATE TABLE hub.review_consent (
  id         uuid        PRIMARY KEY,
  org_id     uuid        NOT NULL REFERENCES hub.org (id),
  user_id    uuid        NOT NULL REFERENCES hub.principal (id),
  family     text        NOT NULL CHECK (family IN ('openai')),
  given_at   timestamptz NOT NULL,
  revoked_at timestamptz NULL,
  CONSTRAINT review_consent_order CHECK (revoked_at IS NULL OR revoked_at >= given_at)
);

-- at most one standing consent of a person per organization and family
CREATE UNIQUE INDEX review_consent_standing ON hub.review_consent (org_id, user_id, family) WHERE revoked_at IS NULL;
-- the standing consents of an organization and family, the oldest first
CREATE INDEX review_consent_org ON hub.review_consent (org_id, family, given_at) WHERE revoked_at IS NULL;

REVOKE ALL ON hub.review_consent FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.review_consent TO {writer};

CREATE TRIGGER review_consent_history AFTER UPDATE OR DELETE ON hub.review_consent
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('org', 'org_id', 'id', '', '', '');
