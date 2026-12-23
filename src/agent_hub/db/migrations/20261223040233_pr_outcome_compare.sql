-- 20261223040233_pr_outcome_compare: the hub's own outcome of each covered link beside the booked one (ADR-1316 P8, compare first)
-- requires: 0019_session_context
-- requires: 0093_pr_watch
-- requires: 20261214110324_core_pulls
-- requires: 20261221213001_pr_watch_pull
--
-- Work package P8 of ADR-1316 moves the outcomes of a task's pull requests from the device's reads to the hub's state.
-- Its first slice compares before anything switches: while the switch `pr_outcomes_compare` is on, the job
-- `contexts.pr_outcomes_compare` derives the outcome of every link of an open task whose pull request the hub's reader
-- keeps (a core pull request tied to the link's task, ADR-1316 P3) from `hub.core_pull` - `merged` at GitHub's
-- `merged_at`, `closed` at GitHub's `closed_at`, else open - and keeps it here beside the outcome the link has booked
-- (`hub.pr_link.outcome`, `outcome_at`: a device's report, or the watch's booking of a merge), with the kind of their
-- difference (`agent_hub.tasks.hub_outcomes.KINDS`). Nothing reads this table to decide anything.
--
-- One row per link, written only when its kind, an outcome or a time changed; `hub_since` is the first pass that saw
-- the hub's current outcome and `kind_since` the first pass that saw the current kind, so the time the hub knew an end
-- before it was booked can be read from the rows. No row is deleted (E-66).

CREATE TABLE hub.pr_link_outcome_compare (
  wg_id          uuid        NOT NULL,
  epoch          integer     NOT NULL,
  tag            text        NOT NULL,
  task_id        uuid        NOT NULL,
  kind           text        NOT NULL CHECK (kind IN ('same', 'hub_ahead', 'booked_ended', 'differs', 'time')),
  hub_outcome    text        NULL CHECK (hub_outcome IN ('merged', 'closed')),
  hub_at         timestamptz NULL,
  booked_outcome text        NULL CHECK (booked_outcome IN ('merged', 'closed')),
  booked_at      timestamptz NULL,
  hub_since      timestamptz NOT NULL,
  kind_since     timestamptz NOT NULL,
  changed_at     timestamptz NOT NULL,
  PRIMARY KEY (wg_id, epoch, tag)
);

REVOKE ALL ON hub.pr_link_outcome_compare FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.pr_link_outcome_compare TO {writer};
