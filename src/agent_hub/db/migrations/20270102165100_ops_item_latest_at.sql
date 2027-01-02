-- 20270102165100_ops_item_latest_at: the newest of the times an item of the operations page was found from
-- requires: 20261231113500_ops_item
--
-- ADR-4753 decision 3, 08-monitoring.md section 8.3. An item that follows from several times is as old as the oldest of
-- them, which is its `measured_at`. After the clock was set back to between the oldest and the newest of them, the item
-- looked current although a part of it is dated in the future. `latest_at` is the newest of these times, and only that
-- one is compared with the clock for a date in the future.
--
-- NULL: `measured_at` is the only time there is. No row changes; the next pass of each job writes the column. The
-- previous hub code runs on this schema: it never names the column, and its new rows have NULL, so they are judged by
-- `measured_at`, as they were before. A row it updates keeps the `latest_at` of an earlier pass: the later one of the two
-- times counts.

ALTER TABLE hub.ops_item
  ADD COLUMN latest_at timestamptz NULL;
