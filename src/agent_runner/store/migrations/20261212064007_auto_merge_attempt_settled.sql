-- 20261212064007_auto_merge_attempt_settled: An auto-merge attempt the hub no longer awaits is marked reported, also without an outcome
-- requires: 20261211125621_auto_merge_attempt
--
-- ADR-695 section 10 point 2 (`github.automerge.settle`): the device asks the hub which of its unreported attempt rows
-- it no longer awaits (`POST /v1/device/auto-merge-attempts`) and marks those reported, so the wipe of a closed task
-- (gate `auto_merge`) is never held by a row the hub will never ask for. Such a row may have no outcome (its daemon
-- stopped during the merge call and the hub no longer awaits it), so `reported_at` no longer requires an outcome: it is
-- the time the hub took the row's outcome or answered that it no longer awaits the attempt. The previous runner code
-- writes `reported_at` only with an outcome and runs on this schema unchanged.
ALTER TABLE runner.auto_merge_attempt DROP CONSTRAINT auto_merge_attempt_check2;
