-- 20261214132141_merge_obligation: a merge of a task's pull request whose A38 reviews at the merged head were not complete and clean opens an obligation that stays until the reviews and the fixes are there (ADR-1153)
--
-- The owner on 2026-12-14: "dir ist schon klar dass ein merge nicht bedeutet auf review 2 und allfällige fixes zu
-- verzichten?" A merge outside the platform (on GitHub, by a person) passes no review rule. The device that reports
-- what became of a task's pull request (`POST /v1/device/pr-outcomes`) reports, with `merged`, the review facts at the
-- merged head (`reviews`: two words, never a comment); the hub decides (`agent_hub.tasks.obligations`).
--
-- `merge_obligation` is one row per merged pull-request link whose reviews were not complete and clean: its task,
-- the link and when the hub opened it. `merge_obligation_step` is what happened since, in order: `facts` (the review
-- facts a report carried, when they differ from the newest ones), `instructed` (the device handed the instruction to
-- the task's session), `fixed` (a later pull request of the task merged after Review 2 found a defect: its link) and
-- `met` (the obligation closed). Both tables are append-only (E-66: the hub never deletes or overwrites them); the
-- state is the newest steps. The hub still cannot read the repository or the number: a row names its link only by
-- `(wg_id, epoch, tag)` of `hub.pr_link`. Nothing exists before the first report: the migration changes nothing for
-- anybody.

CREATE TABLE hub.merge_obligation (
  id         uuid        PRIMARY KEY,
  org_id     uuid        NOT NULL,
  wg_id      uuid        NOT NULL,
  task_id    uuid        NOT NULL,
  epoch      integer     NOT NULL,
  tag        text        NOT NULL,
  opened_at  timestamptz NOT NULL,
  UNIQUE (wg_id, epoch, tag)
);
CREATE INDEX merge_obligation_task ON hub.merge_obligation (task_id);

CREATE TABLE hub.merge_obligation_step (
  obligation_id uuid        NOT NULL REFERENCES hub.merge_obligation (id),
  seq           integer     NOT NULL CHECK (seq >= 1),
  at            timestamptz NOT NULL,
  kind          text        NOT NULL CHECK (kind IN ('facts', 'instructed', 'fixed', 'met')),
  review1       text        NULL CHECK (review1 IN ('ok', 'missing', 'stale', 'unread')),
  review2       text        NULL CHECK (review2 IN ('clean', 'defects', 'missing', 'stale', 'waived', 'model', 'unread')),
  fix_epoch     integer     NULL,
  fix_tag       text        NULL,
  PRIMARY KEY (obligation_id, seq),
  CHECK ((kind = 'facts') = (review1 IS NOT NULL) AND (kind = 'facts') = (review2 IS NOT NULL)),
  CHECK ((kind = 'fixed') = (fix_tag IS NOT NULL) AND (fix_tag IS NULL) = (fix_epoch IS NULL))
);

REVOKE ALL ON hub.merge_obligation, hub.merge_obligation_step FROM PUBLIC;
GRANT SELECT, INSERT ON hub.merge_obligation, hub.merge_obligation_step TO {writer};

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
