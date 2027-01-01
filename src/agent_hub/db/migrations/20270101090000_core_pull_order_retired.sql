-- 20270101090000_core_pull_order_retired: an order of the guard of open pull requests that no longer holds is retired before a device takes it (ADR-1517 section 10)
-- requires: 20261231071500_core_pull_order_limit
--
-- A notice of the guard (`agent_hub.openpulls.store`) stayed on offer until the device of its session took it, also when
-- the step it names was done meanwhile. The guard now asks each pass whether such an order still holds.
--
-- `hub.core_pull_order.retired_at`: when the guard found that an order on offer no longer holds. Only on `notice` and
-- `start`, the kinds a device takes. A retired order nobody took is listed no more and counts as no wake
-- (`agent_hub.openpulls.wakes.gone`). A device that had taken the notice just before still reports it delivered, so both
-- times may be set; the order counts then.
--
-- The hub does not delete (E-66): no row changes, every existing row has null. The history trigger copies the whole row
-- (`hub.keep_row()`), so it needs no change. The previous hub code names its columns, so it runs unchanged on this
-- schema: it lists a retired order as it did before.

ALTER TABLE hub.core_pull_order
  ADD COLUMN retired_at timestamptz
  CONSTRAINT core_pull_order_retired_at CHECK (retired_at IS NULL OR kind IN ('notice', 'start'));
