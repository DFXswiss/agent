-- 20261231071500_core_pull_order_limit: an order of the guard of open pull requests names the next step, and the end of its wakes is recorded (ADR-1517 section 10)
-- requires: 20261219185000_open_pull_counts
-- requires: 20261228154800_core_pull_order_refused
--
-- The guard (`agent_hub.openpulls.store`) woke a task every hour without an end while nothing changed. It now gives a
-- bounded number of wakes per state (`agent_hub.openpulls.wakes`) and then records the order `limit`.
--
-- `hub.core_pull_order`:
-- - the kind `limit`: the wakes of a state are used up. It names its task and no session, as `gave_up` does, and a later
--   state of the same head may record it again, so it is none of the kinds of `core_pull_order_once`;
-- - `next_step`: one word for the step that was open when the order was made (`wakes.STEPS`), only on `notice`, `start`
--   and `limit`; null where the hub did not know it and on every existing row. No name and no personal data;
-- - `core_pull_order_limit`: the attention record asks per task whether the guard gave up (`wakes.limited`).
--
-- The hub does not delete (E-66): no row changes; the history triggers copy the whole row (`hub.keep_row()`), so they
-- need no change. The new CHECK of the kind admits every row the old one did, so no stored row is read for it
-- (`NOT VALID`). The previous hub code names its columns and kinds, so it runs unchanged on this schema.

ALTER TABLE hub.core_pull_order DROP CONSTRAINT core_pull_order_kind_check;
ALTER TABLE hub.core_pull_order ADD CONSTRAINT core_pull_order_kind_check
  CHECK (kind IN ('notice', 'start', 'gave_up', 'waits', 'no_task', 'limit')) NOT VALID;
ALTER TABLE hub.core_pull_order
  ADD COLUMN next_step text
  CONSTRAINT core_pull_order_next_step CHECK (
    next_step IS NULL OR (kind IN ('notice', 'start', 'limit') AND next_step ~ '^[a-z0-9_]{1,40}$')
  );
CREATE INDEX core_pull_order_limit ON hub.core_pull_order (task_id, ordered_at DESC) WHERE kind = 'limit';
