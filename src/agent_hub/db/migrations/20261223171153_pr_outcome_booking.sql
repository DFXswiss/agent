-- 20261223171153_pr_outcome_booking: the hub's booking of covered links' outcomes from its own state and the day's counts of device items for the links whose outcome it holds (ADR-1316 P8, second slice)
-- requires: 0019_session_context
-- requires: 20261210092540_row_history
-- requires: 20261223040233_pr_outcome_compare
--
-- The second slice of work package P8 books what the first one compares: while the switch `pr_outcomes_book` of
-- `src/agent_hub/features.json` is on, the pass of the job `contexts.pr_outcomes_compare` books the hub's outcome of
-- each covered link of an open task whose kind is not `same` (`agent_hub.tasks.hub_booking`) - `merged` or `closed` at
-- GitHub's time, or open again - on `hub.pr_link` as the device's report does, audited `pr.outcome` with the hub as
-- actor when the outcome changes.
--
-- `pr_link_outcome_booking`: one row per link the hub booked, written by each of its bookings. While the switch is on,
-- `POST /v1/device/pr-outcomes` leaves a link with a row alone until the comparison's pass wrote that the link left
-- coverage (`pr_link_outcome_compare.covered` false), and a booked merge for good; while it is off the device's report
-- books every link as before (the fallback) and the rows stay. Every change of a watched column and the removal with
-- its link (`ON DELETE CASCADE`, as `pr_link_outcome_compare`) are kept in `hub.row_history` by the trigger
-- `pr_link_outcome_booking_history` (E-66); the hub never deletes.
--
-- `pr_link_outcome_report_day`: per UTC day, how many items of devices' reports for links whose outcome the hub holds
-- had the hub's outcome at the same second (`agrees`) or not (`differs`): a device that disagrees there is counted, not
-- silently taken. An update only adds (the pattern of `pr_link_outcome_compare_day`).

CREATE TABLE hub.pr_link_outcome_booking (
  wg_id      uuid        NOT NULL,
  epoch      integer     NOT NULL,
  tag        text        NOT NULL,
  outcome    text        NULL CHECK (outcome IN ('merged', 'closed')),
  outcome_at timestamptz NULL,
  booked_at  timestamptz NOT NULL,
  PRIMARY KEY (wg_id, epoch, tag),
  FOREIGN KEY (wg_id, epoch, tag) REFERENCES hub.pr_link (wg_id, epoch, tag) ON DELETE CASCADE,
  CONSTRAINT pr_link_outcome_booking_at CHECK ((outcome IS NULL) = (outcome_at IS NULL))
);

CREATE TRIGGER pr_link_outcome_booking_history AFTER UPDATE OR DELETE ON hub.pr_link_outcome_booking
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('wg', 'wg_id', 'wg_id,epoch,tag', '', 'outcome,outcome_at,booked_at', '');

CREATE TABLE hub.pr_link_outcome_report_day (
  day   date   NOT NULL,
  kind  text   NOT NULL CHECK (kind IN ('agrees', 'differs')),
  items bigint NOT NULL CHECK (items > 0),
  PRIMARY KEY (day, kind)
);

REVOKE ALL ON hub.pr_link_outcome_booking FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.pr_link_outcome_booking TO {writer};
REVOKE ALL ON hub.pr_link_outcome_report_day FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.pr_link_outcome_report_day TO {writer};
