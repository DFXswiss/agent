-- 20261231080000_coordinator_figures: the questions for the figures of the pull request process of named tasks, and their answers
-- requires: 20261210092540_row_history
--
-- `POST /v1/workgroups/{{wg}}/coordinator-figures` stores a question here, the job `coordinator.figures` computes its
-- answer in small steps, and the same route shows it (`agent_hub.coordinator.figurestore`,
-- docs/platform/coordinator-figures.md). `question` is the digest of the tasks and the period, so the same question
-- waits once per workgroup and its newest answer is one row of an index. An answer holds figures, IDs of tasks, names
-- of repositories with numbers of pull requests, commit IDs and codes, never a text of a person.
--
-- The hub deletes no row (rule E-66): asked again later, the question gets a new row, and every update keeps the row
-- as it was in `hub.row_history`. Additive: the previous hub code neither reads nor needs the table.

CREATE TABLE hub.coordinator_figures (
  id          uuid        PRIMARY KEY,
  org_id      uuid        NOT NULL,
  wg_id       uuid        NOT NULL,
  question    text        NOT NULL CHECK (question ~ '^[0-9a-f]{{64}}$'),
  tasks       uuid[]      NOT NULL CHECK (cardinality(tasks) BETWEEN 1 AND 50),
  since       timestamptz NOT NULL,
  until       timestamptz NOT NULL,
  asked_by    uuid        NOT NULL,
  asked_at    timestamptz NOT NULL,
  state       text        NOT NULL CHECK (state IN ('asked', 'computed', 'failed')),
  -- how often the job began to compute it
  attempts    smallint    NOT NULL DEFAULT 0,
  computed_at timestamptz,
  figures     jsonb,
  CONSTRAINT coordinator_figures_period CHECK (since < until),
  CONSTRAINT coordinator_figures_ended CHECK ((state = 'asked') = (computed_at IS NULL)),
  CONSTRAINT coordinator_figures_computed CHECK ((state = 'computed') = (figures IS NOT NULL))
);
-- the same question waits once per workgroup; it also counts the waiting questions of a workgroup
CREATE UNIQUE INDEX coordinator_figures_asked ON hub.coordinator_figures (wg_id, question) WHERE state = 'asked';
-- the newest answer to a question
CREATE INDEX coordinator_figures_question ON hub.coordinator_figures (wg_id, question, asked_at DESC);
-- the job's next question
CREATE INDEX coordinator_figures_due ON hub.coordinator_figures (asked_at, id) WHERE state = 'asked';

CREATE TRIGGER coordinator_figures_history AFTER UPDATE OR DELETE ON hub.coordinator_figures
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('wg', 'wg_id', 'id', '', '', '');

REVOKE ALL ON hub.coordinator_figures FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.coordinator_figures TO {writer};
