-- 20261222132551_core_pull_open_history_age: the open pull requests older than 24 hours, 3 days and 7 days in every snapshot of the open history, in total and per person and workgroup
-- requires: 20261219191842_core_pull_open_history
--
-- The age filter of the Pull Requests page (ADR-1516 section 11, the owner's order of 2026-12-22) draws in its chart, per
-- slot, the pull requests that were open and older than the chosen age at that time, never today's old ones projected
-- back. The snapshots of `20261219191842_core_pull_open_history` hold no age, so each one now also counts, from the very
-- rows the job `pulls.open_history` reads for it, the open pull requests GitHub opened more than 24 hours, 3 days and
-- 7 days before the snapshot's time (`older_24h`, `older_3d`, `older_7d`, the age of `agent_hub.pulls.age`): in total on
-- the snapshot, per responsible person and workgroup on its person rows.
--
-- Only a complete snapshot holds them, as only a complete one holds the person rows. A snapshot written before this
-- migration holds none (null): its figure is absent, and the chart shows a gap there, never a zero and never an
-- estimate. The three are null together and each lies within the next wider one and the open total.
--
-- The tables stay append-only (E-66): a new nullable column without a default rewrites and updates no row, so the
-- triggers that refuse a change are untouched.

ALTER TABLE hub.core_pull_open_snapshot
  ADD COLUMN older_24h integer CHECK (older_24h >= 0),
  ADD COLUMN older_3d  integer CHECK (older_3d >= 0),
  ADD COLUMN older_7d  integer CHECK (older_7d >= 0),
  ADD CONSTRAINT core_pull_open_snapshot_older_together
    CHECK ((older_24h IS NULL) = (older_3d IS NULL) AND (older_3d IS NULL) = (older_7d IS NULL)),
  ADD CONSTRAINT core_pull_open_snapshot_older_complete CHECK (older_24h IS NULL OR complete),
  ADD CONSTRAINT core_pull_open_snapshot_older_nested
    CHECK (older_7d <= older_3d AND older_3d <= older_24h AND older_24h <= total);

ALTER TABLE hub.core_pull_open_person
  ADD COLUMN older_24h integer CHECK (older_24h >= 0),
  ADD COLUMN older_3d  integer CHECK (older_3d >= 0),
  ADD COLUMN older_7d  integer CHECK (older_7d >= 0),
  ADD CONSTRAINT core_pull_open_person_older_together
    CHECK ((older_24h IS NULL) = (older_3d IS NULL) AND (older_3d IS NULL) = (older_7d IS NULL)),
  ADD CONSTRAINT core_pull_open_person_older_nested
    CHECK (older_7d <= older_3d AND older_3d <= older_24h AND older_24h <= open);
