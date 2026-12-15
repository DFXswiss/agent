-- 20261214132141_merge_obligation: a merge of a task's pull request whose A38 reviews at the merged head were not complete and clean opens an obligation that stays until the reviews and the fixes are there (ADR-1153)
-- requires: 20261214110324_core_pulls
--
-- The owner on 2026-12-14: "dir ist schon klar dass ein merge nicht bedeutet auf review 2 und allfällige fixes zu
-- verzichten?" A merge outside the platform (on GitHub, by a person) passes no review rule. Two sources tell the hub of
-- a merge and its review facts at the merged head (`agent_hub.tasks.obligations`): the device that reports what became
-- of a task's pull request (`POST /v1/device/pr-outcomes`, `reviews`: two words, never a comment; source `device`), and
-- the hub's own state of the pull requests of the core repositories (ADR-1137, `hub.core_pull` with its responsible
-- task of `hub.core_pull_task`; source `hub`).
--
-- `merge_obligation` is one row per merged pull request whose reviews were not complete and clean: its task, the
-- pull-request link `(wg_id, epoch, tag)` of `hub.pr_link` and/or the core pull request `(repo_id, number)` of
-- `hub.core_pull` it was opened for, and when the hub opened it. One merge has one obligation: a device's report of a
-- core pull request names it in the clear (`pull`), and the hub attaches the link to the obligation the core pull
-- request already has (step `linked`). `merge_obligation_step` is what happened since, in order: `facts` (review facts
-- with their source, when they differ from the newest ones of that source), `linked` (the link of a device's report:
-- `epoch`, `tag`), `instructed` (the device handed the instruction to the task's session), `fixed` (a later pull request
-- of the task merged after Review 2 found a defect: its link `epoch`, `tag` or its core pull request `number` in the
-- same repository) and `met` (the obligation closed). `merge_review` keeps the review facts a device reported per
-- merged link (below). The three tables are append-only (E-66: the hub never deletes or overwrites them); the state is
-- the newest rows. Nothing exists before the first report or merge: the migration changes nothing for anybody.

CREATE TABLE hub.merge_obligation (
  id         uuid        PRIMARY KEY,
  org_id     uuid        NOT NULL,
  wg_id      uuid        NOT NULL,
  task_id    uuid        NOT NULL,
  epoch      integer     NULL,
  tag        text        NULL,
  repo_id    uuid        NULL REFERENCES hub.core_repo (id),
  number     integer     NULL CHECK (number > 0),
  opened_at  timestamptz NOT NULL,
  CHECK ((epoch IS NULL) = (tag IS NULL)),
  CHECK ((repo_id IS NULL) = (number IS NULL)),
  CHECK (tag IS NOT NULL OR repo_id IS NOT NULL),
  UNIQUE (wg_id, epoch, tag),
  UNIQUE (repo_id, number)
);
CREATE INDEX merge_obligation_task ON hub.merge_obligation (task_id);

CREATE TABLE hub.merge_obligation_step (
  -- a plain ID without a foreign key, as the append-only tables of 20261214110324_core_pulls keep theirs
  obligation_id uuid        NOT NULL,
  seq           integer     NOT NULL CHECK (seq >= 1),
  at            timestamptz NOT NULL,
  kind          text        NOT NULL CHECK (kind IN ('facts', 'linked', 'instructed', 'fixed', 'met')),
  source        text        NULL CHECK (source IN ('device', 'hub')),
  review1       text        NULL CHECK (review1 IN ('ok', 'missing', 'stale', 'unread')),
  review2       text        NULL CHECK (review2 IN ('clean', 'defects', 'missing', 'stale', 'model', 'unread')),
  epoch         integer     NULL,
  tag           text        NULL,
  number        integer     NULL CHECK (number > 0),
  PRIMARY KEY (obligation_id, seq),
  CHECK ((kind = 'facts') = (source IS NOT NULL) AND (kind = 'facts') = (review1 IS NOT NULL)
    AND (kind = 'facts') = (review2 IS NOT NULL)),
  CHECK ((epoch IS NULL) = (tag IS NULL)),
  CHECK (kind <> 'linked' OR (tag IS NOT NULL AND number IS NULL)),
  CHECK (kind <> 'fixed' OR ((tag IS NULL) <> (number IS NULL))),
  CHECK (kind IN ('linked', 'fixed') OR (tag IS NULL AND number IS NULL))
);
CREATE INDEX merge_obligation_step_link ON hub.merge_obligation_step (epoch, tag) WHERE kind = 'linked';
-- The closed obligations (ADR-1191: every call within 100 ms): `?state=obligation` of the pull-request list and the
-- job's due list test each obligation of a workgroup for its `met` step with one lookup here.
CREATE INDEX merge_obligation_step_met ON hub.merge_obligation_step (obligation_id) WHERE kind = 'met';

-- `merge_review` keeps the review facts a device of this change reported with a merged link: a first row without
-- words while it has read none (the link waits for its facts and keeps its task open), then every change of the read
-- words (`none` for a base without A38 reviews). The hub asks the device to read them (`read_reviews`).
CREATE TABLE hub.merge_review (
  wg_id    uuid        NOT NULL,
  epoch    integer     NOT NULL,
  tag      text        NOT NULL,
  seq      integer     NOT NULL CHECK (seq >= 1),
  at       timestamptz NOT NULL,
  review1  text        NULL CHECK (review1 IN ('ok', 'missing', 'stale', 'none')),
  review2  text        NULL CHECK (review2 IN ('clean', 'defects', 'missing', 'stale', 'model', 'none')),
  PRIMARY KEY (wg_id, epoch, tag, seq),
  CHECK ((review1 IS NULL) = (review2 IS NULL))
);

REVOKE ALL ON hub.merge_obligation, hub.merge_obligation_step, hub.merge_review FROM PUBLIC;
GRANT SELECT, INSERT ON hub.merge_obligation, hub.merge_obligation_step, hub.merge_review TO {writer};

CREATE TRIGGER merge_obligation_no_change BEFORE UPDATE OR DELETE ON hub.merge_obligation
  FOR EACH ROW EXECUTE FUNCTION hub.refuse_change();
CREATE TRIGGER merge_obligation_no_truncate BEFORE TRUNCATE ON hub.merge_obligation
  FOR EACH STATEMENT EXECUTE FUNCTION hub.refuse_change();
ALTER TABLE hub.merge_obligation ENABLE ALWAYS TRIGGER merge_obligation_no_change;
ALTER TABLE hub.merge_obligation ENABLE ALWAYS TRIGGER merge_obligation_no_truncate;
CREATE TRIGGER merge_obligation_step_no_change BEFORE UPDATE OR DELETE ON hub.merge_obligation_step
  FOR EACH ROW EXECUTE FUNCTION hub.refuse_change();
CREATE TRIGGER merge_obligation_step_no_truncate BEFORE TRUNCATE ON hub.merge_obligation_step
  FOR EACH STATEMENT EXECUTE FUNCTION hub.refuse_change();
ALTER TABLE hub.merge_obligation_step ENABLE ALWAYS TRIGGER merge_obligation_step_no_change;
ALTER TABLE hub.merge_obligation_step ENABLE ALWAYS TRIGGER merge_obligation_step_no_truncate;
CREATE TRIGGER merge_review_no_change BEFORE UPDATE OR DELETE ON hub.merge_review
  FOR EACH ROW EXECUTE FUNCTION hub.refuse_change();
CREATE TRIGGER merge_review_no_truncate BEFORE TRUNCATE ON hub.merge_review
  FOR EACH STATEMENT EXECUTE FUNCTION hub.refuse_change();
ALTER TABLE hub.merge_review ENABLE ALWAYS TRIGGER merge_review_no_change;
ALTER TABLE hub.merge_review ENABLE ALWAYS TRIGGER merge_review_no_truncate;
