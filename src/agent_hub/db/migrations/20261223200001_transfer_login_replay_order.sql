-- 20261223200001_transfer_login_replay_order: a login request is bound to its record, and a record's done moves have a completion order (ADR-1882 amendment)
-- requires: 20261223155634_subscription_transfer_item_last_done
-- requires: 20261223194021_subscription_transfer_item_one_pending
--
-- ADR-1882 as amended on 2026-12-23, findings 5 and 6 of the second review of #2302. Three parts; the previous hub code
-- runs on this schema unchanged (it names none of the new columns, and its writes of transfer items go through the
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
--    The trigger `subscription_transfer_item_done_seq` sets it when an item becomes `done` (or is inserted `done`): one
--    more than the record's newest done item, read through the unique index
--    `subscription_transfer_item_credential_last`, one entry. Every move of one record runs under both owners' locks
--    (`orgowned._lock_owners`), and consecutive moves of a record share an owner, so two of them never number at once;
--    the unique index refuses a number twice anyway. The way back (`orgowned._MOVED_BY`) takes the record's highest
--    number, never the wall clock of `updated_at`, which two moves may share. Backfill: the done items there are
--    numbered per record in the order of their `updated_at` and job ID (the second program's transfer is not released
--    yet; production holds few or no done items). `subscription_transfer_item_credential_done` (by `updated_at`) stays
--    for the previous hub code during the roll-out.
--
-- 3. The upgrade boundary of part 1 (Review 2 of #2325 at 578ed9f5): a request whose first write committed through the
--    previous hub code - before this migration, or after it during the roll-out, as that code never binds - holds no
--    binding, and the hub cannot tell it from a request that never wrote. Such a request must never supply its binding
--    for the first time after a move, so a move waits for it: the trigger `subscription_transfer_item_login_open`
--    refuses an item of a record of the second program's login (`openai_subscription`) that becomes `done` while its
--    former owner has an active (`pending`, `delivered`) `program.login` without a binding - the person's own
--    (`org_id` NULL, `user_id` the person) or an admin's naming the organization (`org_id`) -, by the constraint name
--    `subscription_transfer_item_login_open` (`check_violation`), which the hub answers `409 conflict` with the reason
--    `in_use` (`orgowned.put_item`). It holds for every writer, also the previous hub code, whose item write fails
--    then; such a request ends within its 15 minutes (`expired`) or with its answer, and the move is repeated. The
--    partial index `device_request_program_login_unbound` holds only those requests, one probe per item. A request
--    bound by the hub of this change writes nothing else (part 1), so it does not hold a move up.
--
-- During a backup restore (`agent_hub.restoring`) the triggers keep what the file holds: a row with a number keeps it,
-- only a done row without one is numbered, and no restored item is refused.

ALTER TABLE hub.device_request ADD COLUMN credential_id uuid NULL;

-- the active login requests without a binding, by the owner whose record their write names (part 3)
CREATE INDEX device_request_program_login_unbound ON hub.device_request ((coalesce(org_id, user_id)))
  WHERE kind = 'program.login' AND state IN ('pending', 'delivered') AND credential_id IS NULL;

ALTER TABLE hub.subscription_transfer_item ADD COLUMN done_seq integer NULL;

-- the completion order of a record's done moves, for every writer
CREATE FUNCTION hub.subscription_transfer_item_done_seq() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF NEW.state = 'done' AND NEW.done_seq IS NULL
      AND (TG_OP = 'INSERT' OR OLD.state IS DISTINCT FROM 'done') THEN
    NEW.done_seq := 1 + coalesce((SELECT i.done_seq FROM hub.subscription_transfer_item i
      WHERE i.credential_id = NEW.credential_id AND i.state = 'done' ORDER BY i.done_seq DESC LIMIT 1), 0);
  END IF;
  RETURN NEW;
END
$$;
REVOKE ALL ON FUNCTION hub.subscription_transfer_item_done_seq() FROM PUBLIC;
CREATE TRIGGER subscription_transfer_item_done_seq BEFORE INSERT OR UPDATE OF state ON hub.subscription_transfer_item
  FOR EACH ROW EXECUTE FUNCTION hub.subscription_transfer_item_done_seq();
ALTER TABLE hub.subscription_transfer_item ENABLE ALWAYS TRIGGER subscription_transfer_item_done_seq;

-- no move of a login while its former owner has an active login request without a binding (part 3), for every writer
CREATE FUNCTION hub.subscription_transfer_item_login_open() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF NEW.state = 'done' AND (TG_OP = 'INSERT' OR OLD.state IS DISTINCT FROM 'done')
      AND current_setting('agent_hub.restoring', true) IS DISTINCT FROM 'on'
      AND EXISTS (SELECT 1 FROM hub.credential c WHERE c.id = NEW.credential_id AND c.kind = 'openai_subscription')
      AND EXISTS (SELECT 1 FROM hub.device_request r WHERE coalesce(r.org_id, r.user_id) = NEW.from_owner
        AND r.kind = 'program.login' AND r.state IN ('pending', 'delivered') AND r.credential_id IS NULL) THEN
    RAISE EXCEPTION 'a login moves only once its former owner has no open login request without a binding'
      USING ERRCODE = 'check_violation', CONSTRAINT = 'subscription_transfer_item_login_open';
  END IF;
  RETURN NEW;
END
$$;
REVOKE ALL ON FUNCTION hub.subscription_transfer_item_login_open() FROM PUBLIC;
CREATE TRIGGER subscription_transfer_item_login_open BEFORE INSERT OR UPDATE OF state ON hub.subscription_transfer_item
  FOR EACH ROW EXECUTE FUNCTION hub.subscription_transfer_item_login_open();
ALTER TABLE hub.subscription_transfer_item ENABLE ALWAYS TRIGGER subscription_transfer_item_login_open;

-- the backfill: the numbers of the done items there
UPDATE hub.subscription_transfer_item i SET done_seq = n.seq FROM (
  SELECT transfer_id, credential_id,
    row_number() OVER (PARTITION BY credential_id ORDER BY updated_at, transfer_id)::integer AS seq
  FROM hub.subscription_transfer_item WHERE state = 'done') n
  WHERE i.transfer_id = n.transfer_id AND i.credential_id = n.credential_id;

ALTER TABLE hub.subscription_transfer_item ADD CONSTRAINT subscription_transfer_item_done_numbered
  CHECK (state <> 'done' OR done_seq IS NOT NULL);

CREATE UNIQUE INDEX subscription_transfer_item_credential_last
  ON hub.subscription_transfer_item (credential_id, done_seq) WHERE state = 'done';
