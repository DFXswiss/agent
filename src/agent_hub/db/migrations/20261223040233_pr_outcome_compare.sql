-- 20261223040233_pr_outcome_compare: the hub's own outcome of each covered link beside the booked one (ADR-1316 P8, compare first)
-- requires: 0019_session_context
-- requires: 0093_pr_watch
-- requires: 20261210092540_row_history
-- requires: 20261214110324_core_pulls
-- requires: 20261221213001_pr_watch_pull
--
-- Work package P8 of ADR-1316 moves the outcomes of a task's pull requests from the device's reads to the hub's state.
-- Its first slice compares before anything switches: while the switch `pr_outcomes_compare` of
-- `src/agent_hub/features.json` is on, the job `contexts.pr_outcomes_compare` (`agent_hub.tasks.hub_outcomes`) derives
-- the outcome of every covered link from `hub.core_pull` - `merged` at GitHub's `merged_at`, `closed` at GitHub's
-- `closed_at`, else open - and keeps it here beside the outcome the link has booked (`hub.pr_link.outcome`,
-- `outcome_at`, `outcome_seen_at`), with the kind of their difference. Nothing reads these tables to decide anything.
--
-- Covered is a link for which the watch serves its reader's state (ADR-1316 P3: the conditions of
-- `agent_hub.contexts.watch`, `WATCHED_OPEN` and `PULL_STATE`, including a closed task's link an open task adopted,
-- whose watching task `task_id` names), with one deliberate difference: only a link a session made
-- (`pr_link.session_id`), because nothing ever books the outcome of a person's link.
--
-- `pr_link_outcome_compare`: one row per link the job ever covered, written only when a value of its comparison
-- changes, the link leaves coverage or returns to it (`changed_at`). When the link leaves, the row says so (`covered`
-- false, `left_reason`): `closed` after one last comparison once the link's task closed (the usual end: the report that
-- books the outcome closes the task), `reader` when the reader's state of the link is no longer served (the row keeps
-- its last kind; its last comparison follows once the reader serves it again and the link is not open). `hub_since` and
-- `hub_changed_at` (the reader row's `changed_at` then) are kept while the hub's outcome and its time stay the same,
-- `kind_since` while the kind stays; with `booked_seen_at` they give the hub's lead over the booking. Every change of a
-- watched column and the removal with its link (`ON DELETE CASCADE`, as `pr_link_watch`) are kept in `hub.row_history`
-- by the trigger `pr_link_outcome_compare_history` (E-66); the job never deletes.
--
-- `pr_link_outcome_compare_day`: per UTC day and kind, how many times a link's kind became that kind (a new row or a
-- change of its kind), so a difference that resolves stays counted; an update only adds (the pattern of
-- `github_delivery_count`).
--
-- `pr_link_outcome_compare_cycle`: one row of the job, the newest complete cycle of its passes over every watch row
-- (`started_at` the pass that began at the first watch row, `completed_at` the pass that reached the last one): a
-- covered row whose `changed_at` is older was compared within that cycle and had not changed, so a reader takes
-- `covered` and the cycle as the row's freshness. Moved by the job only; a restored hub writes it again.

CREATE TABLE hub.pr_link_outcome_compare (
  wg_id          uuid        NOT NULL,
  epoch          integer     NOT NULL,
  tag            text        NOT NULL,
  task_id        uuid        NOT NULL,
  kind           text        NOT NULL CHECK (kind IN ('same', 'hub_ahead', 'booked_ended', 'differs', 'time')),
  covered        boolean     NOT NULL,
  left_reason    text        NULL CHECK (left_reason IN ('closed', 'reader')),
  hub_outcome    text        NULL CHECK (hub_outcome IN ('merged', 'closed')),
  hub_at         timestamptz NULL,
  booked_outcome text        NULL CHECK (booked_outcome IN ('merged', 'closed')),
  booked_at      timestamptz NULL,
  booked_seen_at timestamptz NULL,
  hub_changed_at timestamptz NULL,
  hub_since      timestamptz NOT NULL,
  kind_since     timestamptz NOT NULL,
  changed_at     timestamptz NOT NULL,
  PRIMARY KEY (wg_id, epoch, tag),
  FOREIGN KEY (wg_id, epoch, tag) REFERENCES hub.pr_link (wg_id, epoch, tag) ON DELETE CASCADE,
  CONSTRAINT pr_link_outcome_compare_left CHECK (covered = (left_reason IS NULL))
);

CREATE TRIGGER pr_link_outcome_compare_history AFTER UPDATE OR DELETE ON hub.pr_link_outcome_compare
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('wg', 'wg_id', 'wg_id,epoch,tag', '', 'task_id,kind,covered,left_reason,hub_outcome,hub_at,booked_outcome,booked_at,booked_seen_at,hub_changed_at,hub_since,kind_since', '');

CREATE TABLE hub.pr_link_outcome_compare_day (
  day     date   NOT NULL,
  kind    text   NOT NULL CHECK (kind IN ('same', 'hub_ahead', 'booked_ended', 'differs', 'time')),
  changes bigint NOT NULL CHECK (changes > 0),
  PRIMARY KEY (day, kind)
);

CREATE TABLE hub.pr_link_outcome_compare_cycle (
  job          text        PRIMARY KEY CHECK (job = 'contexts.pr_outcomes_compare'),
  started_at   timestamptz NOT NULL,
  completed_at timestamptz NOT NULL CHECK (completed_at >= started_at)
);

REVOKE ALL ON hub.pr_link_outcome_compare FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.pr_link_outcome_compare TO {writer};
REVOKE ALL ON hub.pr_link_outcome_compare_day FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.pr_link_outcome_compare_day TO {writer};
REVOKE ALL ON hub.pr_link_outcome_compare_cycle FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.pr_link_outcome_compare_cycle TO {writer};
