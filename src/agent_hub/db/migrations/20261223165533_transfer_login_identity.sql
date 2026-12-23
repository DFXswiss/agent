-- 20261223165533_transfer_login_identity: a login request is bound to its record, a done move has a completion order, and a deleted record ends its pending items (ADR-1882 amendment)
-- requires: 20261223155634_subscription_transfer_item_last_done
--
-- ADR-1882 as amended on 2026-12-23, the second review of #2302. Three parts, each read by the hub of this change only;
-- the previous hub code runs on this schema unchanged (it names none of the new columns, and its writes go through the
-- triggers like every other writer's).
--
-- 1. `hub.device_request.credential_id`: the record the first stored write of a `program.login` request named
--    (`agent_hub.requests.store.bind_record`, in the write's transaction). A repeat of that write - its answer lost, and
--    the record moved to another owner meanwhile - reads the former owner's slot empty and names a new record ID; the
--    request is bound to the first one, so the repeat is refused and no second record of the same login is created
--    under the former owner. NULL for every other request and before the first write. A new nullable column without
--    default rewrites no row.
--
-- 2. `hub.subscription_transfer_item.done_seq`: the completion order of a record's done moves, 1, 2, 3, ... per record.
--    The trigger `subscription_transfer_item_fill` sets it when an item becomes `done` (or is inserted `done`): one more
--    than the record's newest done item, read through the unique index `subscription_transfer_item_credential_last`,
--    one entry. Every move of one record runs under both owners' locks (`orgowned._lock_owners`), and consecutive moves
--    of a record share an owner, so two of them never number at once; the unique index refuses a number twice anyway.
--    The way back (`orgowned._MOVED_BY`) takes the record's highest number, never the wall clock of `updated_at`, which
--    two moves may share. Backfill: the done items there are numbered per record in the order of their `updated_at`
--    and job ID (the second program's transfer is not released yet; production holds few or no done items).
--    `subscription_transfer_item_credential_done` (by `updated_at`) stays for the previous hub code during the roll-out.
--
-- 3. `hub.subscription_transfer_item.further`: the item moves a further subscription of the first program (a
--    `claude_subscription` that is not primary), set by the same trigger on insert from the record (one probe of the
--    primary key of `hub.credential`). The bound of further subscriptions of a target (`orgowned._PENDING_FURTHER`)
--    counts only these pending items through the partial index `subscription_transfer_item_further_pending`, no join:
--    every row it reads counts. The trigger `credential_ends_transfer_items` ends the pending items of a deleted record
--    (`failed`, reason `deleted`, counted in their job), so no pending item outlives its record; a start admits a
--    further item only while the target's records and pending further items stay within `MAX_SUBSCRIPTIONS`, so the
--    count reads at most that many rows. Backfill: the mark from the records that exist, and the pending items of
--    records deleted before this migration end the same way.
--
-- During a backup restore (`agent_hub.restoring`) the triggers keep what the file holds: a row with a number and a mark
-- keeps them, and a deletion ends nothing.

ALTER TABLE hub.device_request ADD COLUMN credential_id uuid NULL;

ALTER TABLE hub.subscription_transfer_item ADD COLUMN done_seq integer NULL;
ALTER TABLE hub.subscription_transfer_item ADD COLUMN further boolean NULL;

-- the completion order and the mark of further subscriptions, for every writer
CREATE FUNCTION hub.subscription_transfer_item_fill() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF TG_OP = 'INSERT' AND NEW.further IS NULL THEN
    NEW.further := EXISTS (SELECT 1 FROM hub.credential c WHERE c.id = NEW.credential_id
      AND c.kind = 'claude_subscription' AND NOT c.is_primary);
  END IF;
  IF NEW.state = 'done' AND NEW.done_seq IS NULL
      AND (TG_OP = 'INSERT' OR OLD.state IS DISTINCT FROM 'done') THEN
    NEW.done_seq := 1 + coalesce((SELECT i.done_seq FROM hub.subscription_transfer_item i
      WHERE i.credential_id = NEW.credential_id AND i.state = 'done' ORDER BY i.done_seq DESC LIMIT 1), 0);
  END IF;
  RETURN NEW;
END
$$;
REVOKE ALL ON FUNCTION hub.subscription_transfer_item_fill() FROM PUBLIC;
CREATE TRIGGER subscription_transfer_item_fill BEFORE INSERT OR UPDATE OF state ON hub.subscription_transfer_item
  FOR EACH ROW EXECUTE FUNCTION hub.subscription_transfer_item_fill();
ALTER TABLE hub.subscription_transfer_item ENABLE ALWAYS TRIGGER subscription_transfer_item_fill;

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

-- the backfill: the marks, the numbers of the done items, and the pending items of records deleted before
UPDATE hub.subscription_transfer_item i SET further = EXISTS (SELECT 1 FROM hub.credential c
  WHERE c.id = i.credential_id AND c.kind = 'claude_subscription' AND NOT c.is_primary);
UPDATE hub.subscription_transfer_item i SET done_seq = n.seq FROM (
  SELECT transfer_id, credential_id,
    row_number() OVER (PARTITION BY credential_id ORDER BY updated_at, transfer_id)::integer AS seq
  FROM hub.subscription_transfer_item WHERE state = 'done') n
  WHERE i.transfer_id = n.transfer_id AND i.credential_id = n.credential_id;
WITH ended AS (
  UPDATE hub.subscription_transfer_item i SET state = 'failed', reason = 'deleted', updated_at = now()
  WHERE i.state = 'pending' AND NOT EXISTS (SELECT 1 FROM hub.credential c WHERE c.id = i.credential_id)
  RETURNING transfer_id
)
UPDATE hub.subscription_transfer t SET failed = t.failed + e.n, updated_at = now()
FROM (SELECT transfer_id, count(*)::integer AS n FROM ended GROUP BY transfer_id) e WHERE t.id = e.transfer_id;

ALTER TABLE hub.subscription_transfer_item ALTER COLUMN further SET NOT NULL;
ALTER TABLE hub.subscription_transfer_item ADD CONSTRAINT subscription_transfer_item_done_seq
  CHECK (state <> 'done' OR done_seq IS NOT NULL);

CREATE UNIQUE INDEX subscription_transfer_item_credential_last
  ON hub.subscription_transfer_item (credential_id, done_seq) WHERE state = 'done';
CREATE INDEX subscription_transfer_item_further_pending
  ON hub.subscription_transfer_item (to_owner) WHERE state = 'pending' AND further;
