-- 20261219185000_open_pull_counts: the guard of open pull requests orders again and counts what it leaves alone (ADR-1517, amendment of 2026-12-19)
-- requires: 20261217203000_core_pull_orders
-- requires: 20261214121724_urgency_hold
--
-- The owner's order of 2026-12-19: every open pull request of the agent repositories has a session that really works on
-- it, and a real blocker is commented and counted, never kept silent (`agent_hub.openpulls.store`).
--
-- `hub.core_pull_order`:
-- - a notice or a start may follow again for the same head and session (`REPEAT_AFTER`), so the one unique index of
--   every kind becomes a unique index of the kinds that are recorded once per head (`gave_up`, `waits`, `no_task`) and a
--   plain index for the newest order of a head;
-- - the kinds `waits` (a pull request that waits for a named person) and `no_task` (one without a responsible task)
--   count what the guard leaves alone; a `no_task` row names no task, every other row names its task.
--
-- `hub.urgency_hold`: a hold may end with the cause `open_pull` (the session's task works on an open pull request).
--
-- The hub does not delete (E-66): no row changes, only constraints and indexes. The previous hub code writes only rows
-- these constraints admit, so it runs on this schema unchanged.

ALTER TABLE hub.core_pull_order DROP CONSTRAINT core_pull_order_kind_check;
ALTER TABLE hub.core_pull_order ADD CONSTRAINT core_pull_order_kind_check
  CHECK (kind IN ('notice', 'start', 'gave_up', 'waits', 'no_task'));
ALTER TABLE hub.core_pull_order DROP CONSTRAINT core_pull_order_check;
ALTER TABLE hub.core_pull_order ADD CONSTRAINT core_pull_order_session_check
  CHECK ((kind IN ('notice', 'start')) = (session_id IS NOT NULL));
ALTER TABLE hub.core_pull_order DROP CONSTRAINT core_pull_order_check2;
ALTER TABLE hub.core_pull_order ADD CONSTRAINT core_pull_order_delivered_check
  CHECK (kind IN ('notice', 'start') OR delivered_at IS NULL);
ALTER TABLE hub.core_pull_order ALTER COLUMN task_id DROP NOT NULL;
ALTER TABLE hub.core_pull_order ADD CONSTRAINT core_pull_order_task_check
  CHECK ((task_id IS NULL) = (kind = 'no_task'));

DROP INDEX hub.core_pull_order_once;
CREATE UNIQUE INDEX core_pull_order_once ON hub.core_pull_order (repo_id, number, head_sha, kind)
  WHERE kind IN ('gave_up', 'waits', 'no_task');
CREATE INDEX core_pull_order_head ON hub.core_pull_order (repo_id, number, head_sha, kind, ordered_at DESC);

ALTER TABLE hub.urgency_hold DROP CONSTRAINT urgency_hold_release_cause_check;
ALTER TABLE hub.urgency_hold ADD CONSTRAINT urgency_hold_release_cause_check
  CHECK (release_cause IN ('figure', 'urgency', 'no_figure', 'switch_off', 'access', 'quota_wait', 'ended',
                           'open_pull'));
