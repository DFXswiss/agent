-- 20261227165119_no_token_files: the token files of the platform devices are no subscriptions any more, so their current state and their prepared course go
-- requires: 20261226203500_subscription_course
--
-- A token file on a device (`operator:<label>`) is no subscription and no access any more (ADR-538, amended
-- 2026-12-27): the hub drops the item `operator_quota` of an earlier runner and lists, counts and orders none.
--
-- What goes, each read by no code of this release:
--
-- - `operator_quota`: the newest snapshot per platform device, a current state. Its delete trigger
--   (`operator_quota_history`, 20261210092540_row_history) copies every row to `hub.row_history` first, so what the
--   devices reported last stays there. At most one row per platform device.
-- - `operator_course`, `operator_newest`, `operator_step_gap` and `operator_step`: the prepared figures of the course of
--   "net free", derived from the samples (rule E-66 class 3c, no history), emptied at once.
--
-- What stays: `operator_sample` (what was measured) until its retention of 90 days ends
-- (`subscriptions.prune_history`), each pruned row with its copy in `hub.row_history`; the limits under the keys
-- `operator:<label>` (`access_limit`), the observations (`access_observation`) and the decisions (`access_decision`),
-- the use counted with the origin `operator`, the events and the audit. The order a live session has on a token file
-- (`session_access`, source `file`) stays until the hub decides again for it, within its periodic review.
--
-- The tables stay, empty: the previous hub code starts on this schema, and a rollback to it fills them again from the
-- next items of the devices.

DELETE FROM hub.operator_quota;
TRUNCATE hub.operator_course, hub.operator_newest, hub.operator_step_gap, hub.operator_step;
