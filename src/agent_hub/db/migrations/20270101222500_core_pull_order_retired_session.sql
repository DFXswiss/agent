-- 20270101222500_core_pull_order_retired_session: no hub lists an order of the guard of open pull requests that was retired (ADR-1517 section 10)
-- requires: 20270101090000_core_pull_order_retired
--
-- 20270101090000_core_pull_order_retired let the hub code from before it list a retired order as before, beside the one
-- that replaced it: a session could get the obsolete instruction as well. Every listing, of that code too, finds the
-- orders of a device by `session_id`. So a retired order nobody took no longer has one.
--
-- `hub.core_pull_order.retired_session`: the session a retired order was for, moved here from `session_id` when the
-- guard retires it (`agent_hub.openpulls.store`). A device that had taken the notice just before still reports it
-- delivered: then the session moves back and the order counts (`agent_hub.notices.pull`). So it is set only on a
-- retired order that is not delivered, and the kinds with a session have it in one of the two columns.
--
-- The hub does not delete (E-66): the orders retired before this migration and never delivered get the same move, and
-- `hub.keep_row()` keeps their row from before. The previous hub code names its columns, so it runs unchanged on this
-- schema. An order it retires meanwhile keeps its `session_id`, and no hub that knows `retired_at` lists it.

ALTER TABLE hub.core_pull_order
  ADD COLUMN retired_session uuid
  CONSTRAINT core_pull_order_retired_session CHECK (
    retired_session IS NULL OR (retired_at IS NOT NULL AND session_id IS NULL AND delivered_at IS NULL)
  );
ALTER TABLE hub.core_pull_order DROP CONSTRAINT core_pull_order_session_check;
ALTER TABLE hub.core_pull_order ADD CONSTRAINT core_pull_order_session_check
  CHECK ((kind IN ('notice', 'start', 'unheard')) = (coalesce(session_id, retired_session) IS NOT NULL)) NOT VALID;

UPDATE hub.core_pull_order SET retired_session = session_id, session_id = NULL
  WHERE retired_at IS NOT NULL AND delivered_at IS NULL;
