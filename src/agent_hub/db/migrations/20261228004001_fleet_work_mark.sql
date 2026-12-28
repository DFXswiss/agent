-- 20261228004001_fleet_work_mark: the rollup pass marks the longest steps of the fleet's charts whose work it changed, and the pass of the fleet's steps recomputes them from that record (ADR-3035)
-- requires: 20261227221157_fleet_step_late_and_redo
--
-- `fleet_work_mark`: one row per longest step of the fleet's charts (21600 s, `ts` a multiple of it since the epoch)
-- whose work a rollup pass changed (`agent_hub.monitoring.rollup.mark_fleet_steps`): the pass marks every such step
-- but the one that holds its clock in the same transaction in which it writes the rollups, before it prunes the raw
-- samples it read them from, so the mark is there exactly when the rollups are. `marks` counts the marks (a new row 1,
-- each further mark of the same step one more); `done` is the count of marks the pass of the fleet's steps
-- (`agent_hub.platform.fleet_steps`) has taken in: it reads at most eight open steps (`done < marks`) per pass,
-- recomputes their platform steps from the rollups and sets `done` to the count it read, so a mark set again while it
-- computes stays open for the next pass. No row is deleted: a step is marked at most once per rollup pass and the rows
-- are at most four a day.
--
-- `fleet_step_cursor.received_through` (`20261227221157_fleet_step_late_and_redo`) is no longer read or written: the
-- marks replace the reading of the raw samples by `received_at`, which the rollup pass may prune in the same transaction
-- in which it takes them in. The column stays for the hub of the release before during a rolling update.

CREATE TABLE hub.fleet_work_mark (
  ts    timestamptz PRIMARY KEY CHECK (extract(epoch FROM ts) % 21600 = 0),
  marks bigint      NOT NULL DEFAULT 1 CHECK (marks > 0),
  done  bigint      NOT NULL DEFAULT 0 CHECK (done BETWEEN 0 AND marks)
);

-- the open marks, newest first: the pass of the fleet's steps reads at most eight
CREATE INDEX fleet_work_mark_open ON hub.fleet_work_mark (ts) WHERE done < marks;

REVOKE ALL ON hub.fleet_work_mark FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.fleet_work_mark TO {writer};
