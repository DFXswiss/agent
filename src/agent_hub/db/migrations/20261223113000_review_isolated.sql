-- 20261223113000_review_isolated: the isolated review task of Review 2 (ADR-1882 amendment of 2026-12-23)
-- requires: 20261221084416_session_combination
--
-- ADR-1882 as amended on 2026-12-23: a task that may not start the reviewer of the preferred Review 2 model itself
-- because it read production logs (ADR-775 section 3), or for which no device takes the reviewer, gets that Review 2
-- from an isolated review task the hub captures (`agent_hub.reviewisolated`). The isolated task receives only the pull
-- request: its repository (`repo_id` of `hub.core_repo`), number, head and base and the model; never the parent's
-- prompt, context or files. It runs only on the organization's record of the family.
--
-- `hub.review_isolated`: one row per pull request, head and model (the unique index `review_isolated_head`), written
-- when the hub refused or could not place such a reviewer (`ordered`), then decided by the job
-- `reviewisolated.sweep`: `started` with the isolated task on the organization's record (`access` `org`), `refused`
-- with `credential_missing` or `no_device` while the organization holds no record or no device runs the program
-- (decided again by the next pass), or `ended` with its outcome. The isolated task's session gets the hub's prompt once
-- (`prompt_at`), and the parent's session is told the isolated task's ID or the refusal and the end (`told_at`,
-- `end_told_at`).
--
-- The hand-over: the isolated task never posts on GitHub (the A38 guard counts only the pull request author's
-- comments). Its `github.comment` of the A38 Review 2 is refused, and the facts of that record the device names in
-- plaintext (`review_once`) are kept once the hub verified them against the head and the model the isolated task's
-- reviewer session ran with (KONZEPT E-80): `handed_at`, `defects`, `blocks_merge` and `record_digest`, the SHA-256
-- of the record's body (never its text, KONZEPT E-67). The parent's session is told to post the record under the pull
-- request author's identity (`handed_told_at`), and the hub accepts that post only with exactly these facts, the digest
-- included, for that head and model. An ended row waits for its end notice only while the parent task had a
-- live main session when it ended (`end_notice`), so the rows of parents that ended stay out of the partial index the
-- notices read (ADR-1191).
--
-- The table is new and additive: the previous hub code starts on this schema and never reads it. It holds IDs, a head,
-- names of a model and a program, states and times, no personal data; the hub deletes no row.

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
  reason            text        NOT NULL CHECK (reason IN ('logs_read', 'no_device')),
  state             text        NOT NULL CHECK (state IN ('ordered', 'started', 'refused', 'ended')),
  refusal           text        NULL CHECK (refusal IN ('credential_missing', 'no_device')),
  access            text        NULL CHECK (access IN ('org')),
  task_id           uuid        NULL REFERENCES hub.task (id),
  outcome           text        NULL CHECK (outcome IN ('posted', 'head_moved', 'session_ended', 'pull_closed')),
  ordered_at        timestamptz NOT NULL,
  decided_at        timestamptz NULL,
  started_at        timestamptz NULL,
  ended_at          timestamptz NULL,
  prompt_at         timestamptz NULL,
  told_at           timestamptz NULL,
  end_told_at       timestamptz NULL,
  end_notice        boolean     NOT NULL DEFAULT true,
  handed_at         timestamptz NULL,
  defects           integer     NULL CHECK (defects >= 0),
  blocks_merge      boolean     NULL,
  record_digest     text        NULL CHECK (record_digest ~ '^[0-9a-f]{{64}}$'),
  handed_told_at    timestamptz NULL,
  CONSTRAINT review_isolated_started CHECK (state <> 'started' OR (task_id IS NOT NULL AND access IS NOT NULL)),
  CONSTRAINT review_isolated_handed CHECK (
    handed_at IS NULL OR (task_id IS NOT NULL AND defects IS NOT NULL AND record_digest IS NOT NULL)
  ),
  CONSTRAINT review_isolated_ended CHECK ((state = 'ended') = (outcome IS NOT NULL)),
  CONSTRAINT review_isolated_refused CHECK ((state = 'refused') = (refusal IS NOT NULL))
);

-- one isolated review per pull request, head and model
CREATE UNIQUE INDEX review_isolated_head ON hub.review_isolated (repo_id, number, head_sha, model_id);
-- the open rows the job decides, the oldest first
CREATE INDEX review_isolated_open ON hub.review_isolated (ordered_at, id) WHERE state IN ('ordered', 'refused', 'started');
-- the row of an isolated task (its sessions' scope, the notices)
CREATE UNIQUE INDEX review_isolated_task ON hub.review_isolated (task_id) WHERE task_id IS NOT NULL;
-- the notices to the parent task's newest main session that are not told yet
CREATE INDEX review_isolated_parent ON hub.review_isolated (parent_task_id)
  WHERE (state IN ('started', 'refused') AND told_at IS NULL) OR (state = 'ended' AND end_told_at IS NULL AND end_notice)
  OR (handed_at IS NOT NULL AND handed_told_at IS NULL AND state = 'started');
-- the handed records of a parent task by head (the check of its `github.comment` and its device's E-80 check)
CREATE INDEX review_isolated_handed ON hub.review_isolated (parent_task_id, head_sha) WHERE handed_at IS NOT NULL;
-- the prompts of started isolated tasks that are not delivered yet
CREATE INDEX review_isolated_prompt ON hub.review_isolated (task_id) WHERE state = 'started' AND prompt_at IS NULL;

REVOKE ALL ON hub.review_isolated FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.review_isolated TO {writer};

CREATE TRIGGER review_isolated_history AFTER UPDATE OR DELETE ON hub.review_isolated
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('org', 'org_id', 'id', '', '', '');
