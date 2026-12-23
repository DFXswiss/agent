-- 20261223202432_subscription_address_head: the current address of each subscription record and organization in a bounded projection, bound to the record version it was sealed for
-- requires: 20261223200000_subscription_address
--
-- ADR-1892 section 6c, the second review of #2312 (findings 1, 3 and 9). The previous hub code runs on this schema
-- unchanged: it names none of the new columns, its inserts go through the trigger like every other writer's, and it
-- never writes the new reason.
--
-- `hub.subscription_address.record_version`: the version of the subscription record the writer opened and sealed the
-- address from (`PUT /v1/subscriptions/{id}/addresses` names it); null for a cleared row and for the rows of before.
-- `reason` `absent`: the writer opened that version and it names no address, so the stored one ends (a cleared row).
--
-- `hub.subscription_address_head`: the current row of each record and organization, one row per pair (its primary
-- key), kept by the trigger `subscription_address_head` of every insert into the history, for every writer; a row is
-- replaced only by a newer history row (`history_id`), so the order of the inserts never matters, also not in a backup
-- restore, which fills it from the restored history (no export carries it). Every read of the current addresses and
-- the clear of a login probe its primary key: one row per pair, however long the history grew.
-- Backfill: the newest history row of each pair.

ALTER TABLE hub.subscription_address ADD COLUMN record_version integer NULL
  CHECK (record_version IS NULL OR record_version >= 1);
ALTER TABLE hub.subscription_address DROP CONSTRAINT subscription_address_reason_check;
ALTER TABLE hub.subscription_address ADD CONSTRAINT subscription_address_reason_check
  CHECK (reason IN ('written', 'login', 'absent'));

CREATE TABLE hub.subscription_address_head (
  record_id      uuid        NOT NULL,
  org_id         uuid        NOT NULL,
  history_id     bigint      NOT NULL,
  epoch          integer     NULL CHECK (epoch IS NULL OR epoch >= 1),
  sealed         text        NULL CHECK (sealed IS NULL OR length(sealed) = 496),
  reason         text        NOT NULL CHECK (reason IN ('written', 'login', 'absent')),
  record_version integer     NULL CHECK (record_version IS NULL OR record_version >= 1),
  written_at     timestamptz NOT NULL,
  PRIMARY KEY (record_id, org_id),
  CHECK ((reason = 'written') = (sealed IS NOT NULL)),
  CHECK ((sealed IS NULL) = (epoch IS NULL))
);

REVOKE ALL ON hub.subscription_address_head FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.subscription_address_head TO {writer};

-- the current row of a pair, for every writer of the history
CREATE FUNCTION hub.subscription_address_head() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  INSERT INTO hub.subscription_address_head AS h
    (record_id, org_id, history_id, epoch, sealed, reason, record_version, written_at)
  VALUES (NEW.record_id, NEW.org_id, NEW.id, NEW.epoch, NEW.sealed, NEW.reason, NEW.record_version, NEW.written_at)
  ON CONFLICT (record_id, org_id) DO UPDATE SET history_id = EXCLUDED.history_id, epoch = EXCLUDED.epoch,
    sealed = EXCLUDED.sealed, reason = EXCLUDED.reason, record_version = EXCLUDED.record_version,
    written_at = EXCLUDED.written_at
  WHERE h.history_id < EXCLUDED.history_id;
  RETURN NULL;
END
$$;
REVOKE ALL ON FUNCTION hub.subscription_address_head() FROM PUBLIC;
CREATE TRIGGER subscription_address_head AFTER INSERT ON hub.subscription_address
  FOR EACH ROW EXECUTE FUNCTION hub.subscription_address_head();
ALTER TABLE hub.subscription_address ENABLE ALWAYS TRIGGER subscription_address_head;

-- the backfill, after the trigger: an insert that waited for this migration's lock goes through the trigger
INSERT INTO hub.subscription_address_head
  (record_id, org_id, history_id, epoch, sealed, reason, record_version, written_at)
SELECT DISTINCT ON (record_id, org_id) record_id, org_id, id, epoch, sealed, reason, record_version, written_at
FROM hub.subscription_address ORDER BY record_id, org_id, id DESC
ON CONFLICT (record_id, org_id) DO NOTHING;
