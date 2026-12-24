-- 20261223172212_subscription_transfer_item_further: the pending items of further subscriptions are marked and counted by their own index, and a deleted record ends its pending items (ADR-1882 amendment)
-- requires: 20261223155634_subscription_transfer_item_last_done
--
-- ADR-1882 as amended on 2026-12-23, the second review of #2302 (finding 7). The previous hub code runs on this schema
-- unchanged: it names none of the new columns, and its inserts and deletions go through the triggers like every other
-- writer's.
--
-- `hub.subscription_transfer_item.further`: the item moves a further subscription of the first program (a
-- `claude_subscription` that is not primary), set by the trigger `subscription_transfer_item_further` on insert from
-- the record (one probe of the primary key of `hub.credential`). The bound of further subscriptions of a target
-- (`orgowned._PENDING_FURTHER`) counts only these pending items through the partial index
-- `subscription_transfer_item_further_pending`, no join: every row it reads counts. The trigger
-- `credential_ends_transfer_items` ends the pending items of a deleted subscription record (`failed`, reason `deleted`,
-- counted in their job), so no pending item outlives its record; a start admits a further item only while the target's
-- records and pending further items stay within `MAX_SUBSCRIPTIONS`, so the count reads at most that many rows.
-- Backfill: the mark from the records that exist, and the pending items of records deleted before this migration end
-- the same way (production holds few items: the transfers of ADR-1892 are started by hand).
--
-- During a backup restore (`agent_hub.restoring`) a row keeps the mark its file holds (the trigger fills only a
-- missing one), and a deletion ends nothing.

ALTER TABLE hub.subscription_transfer_item ADD COLUMN further boolean NULL;

-- the mark of an item of a further subscription, for every writer
CREATE FUNCTION hub.subscription_transfer_item_further() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF NEW.further IS NULL THEN
    NEW.further := EXISTS (SELECT 1 FROM hub.credential c WHERE c.id = NEW.credential_id
      AND c.kind = 'claude_subscription' AND NOT c.is_primary);
  END IF;
  RETURN NEW;
END
$$;
REVOKE ALL ON FUNCTION hub.subscription_transfer_item_further() FROM PUBLIC;
CREATE TRIGGER subscription_transfer_item_further BEFORE INSERT ON hub.subscription_transfer_item
  FOR EACH ROW EXECUTE FUNCTION hub.subscription_transfer_item_further();
ALTER TABLE hub.subscription_transfer_item ENABLE ALWAYS TRIGGER subscription_transfer_item_further;

-- a deleted record ends its pending items, counted as failed in their jobs
CREATE FUNCTION hub.credential_ends_transfer_items() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF current_setting('agent_hub.restoring', true) IS NOT DISTINCT FROM 'on' THEN
    RETURN NULL;
  END IF;
  WITH ended AS (
    UPDATE hub.subscription_transfer_item SET state = 'failed', reason = 'deleted', updated_at = now()
    WHERE credential_id = OLD.id AND state = 'pending' RETURNING transfer_id
  )
  UPDATE hub.subscription_transfer t SET failed = t.failed + e.n, updated_at = now()
  FROM (SELECT transfer_id, count(*)::integer AS n FROM ended GROUP BY transfer_id) e WHERE t.id = e.transfer_id;
  RETURN NULL;
END
$$;
REVOKE ALL ON FUNCTION hub.credential_ends_transfer_items() FROM PUBLIC;
CREATE TRIGGER credential_ends_transfer_items AFTER DELETE ON hub.credential
  FOR EACH ROW WHEN (OLD.kind IN ('claude_subscription', 'openai_subscription'))
  EXECUTE FUNCTION hub.credential_ends_transfer_items();
ALTER TABLE hub.credential ENABLE ALWAYS TRIGGER credential_ends_transfer_items;

-- the backfill: the marks, and the pending items of records deleted before
UPDATE hub.subscription_transfer_item i SET further = EXISTS (SELECT 1 FROM hub.credential c
  WHERE c.id = i.credential_id AND c.kind = 'claude_subscription' AND NOT c.is_primary);
WITH ended AS (
  UPDATE hub.subscription_transfer_item i SET state = 'failed', reason = 'deleted', updated_at = now()
  WHERE i.state = 'pending' AND NOT EXISTS (SELECT 1 FROM hub.credential c WHERE c.id = i.credential_id)
  RETURNING transfer_id
)
UPDATE hub.subscription_transfer t SET failed = t.failed + e.n, updated_at = now()
FROM (SELECT transfer_id, count(*)::integer AS n FROM ended GROUP BY transfer_id) e WHERE t.id = e.transfer_id;

ALTER TABLE hub.subscription_transfer_item ALTER COLUMN further SET NOT NULL;

CREATE INDEX subscription_transfer_item_further_pending
  ON hub.subscription_transfer_item (to_owner) WHERE state = 'pending' AND further;
