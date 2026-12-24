-- 20261223194021_subscription_transfer_item_one_pending: at most one pending transfer item per record, so a deletion ends at most one item and one job
-- requires: 20261223172212_subscription_transfer_item_further
--
-- The second review of #2311 (ADR-1882 amendment): a further subscription could be reserved by several pending items
-- (jobs of other IDs towards one target, or towards other organizations), so the trigger `credential_ends_transfer_items`
-- of a deletion updated an unbounded number of items and jobs. A start now reserves every record it names
-- (`orgowned._reserve_program` under the owners' locks: `duplicate`, or the release of an obsolete item), and the unique
-- index below holds it for every writer, so a deletion ends at most one item and one job.
-- Backfill: the newest pending item of a record stays, the older ones end as a start releases them (`failed`, reason
-- `released`), counted in their jobs (production holds few items: the transfers of ADR-1892 are started by hand).
-- The previous hub code runs on this schema unchanged: it never inserts a second pending item of a primary record, and
-- an insert of a second one of a further record fails with a unique violation instead of reserving it twice.

WITH ranked AS (
  SELECT transfer_id, credential_id,
    row_number() OVER (PARTITION BY credential_id ORDER BY updated_at DESC, transfer_id DESC) AS n
  FROM hub.subscription_transfer_item WHERE state = 'pending'
), ended AS (
  UPDATE hub.subscription_transfer_item i SET state = 'failed', reason = 'released', updated_at = now()
  FROM ranked r WHERE r.n > 1 AND i.transfer_id = r.transfer_id AND i.credential_id = r.credential_id
  RETURNING i.transfer_id
)
UPDATE hub.subscription_transfer t SET failed = t.failed + e.n, updated_at = now()
FROM (SELECT transfer_id, count(*)::integer AS n FROM ended GROUP BY transfer_id) e WHERE t.id = e.transfer_id;

CREATE UNIQUE INDEX subscription_transfer_item_one_pending
  ON hub.subscription_transfer_item (credential_id) WHERE state = 'pending';
