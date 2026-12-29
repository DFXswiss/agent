-- 20261229001031_subscription_state_by_record: readings, refusals and observed limits by record
-- requires: 20261227143500_subscription_failure
-- requires: 20261227125214_credential_update_history
--
-- ADR-1892 section 6g: what the hub knows of a subscription is kept with its record, whoever owns it and whether or not
-- it is the record a form without an ID means. Until now the reading, the refusal and the observed limit of a person's
-- primary first-program record were kept by its owner (`hub.quota_snapshot`, `hub.quota_unreadable`,
-- `hub.quota_limit`), those of every other record with the record (`hub.subscription_quota`).
--
-- - `hub.subscription_quota.unreadable_since`: since when the provider refuses the read, however often it is read again
--   (null: it does not, or a refusal the previous hub code stored, which began at `fetched_at` at the latest).
-- - `hub.subscription_limit`: the latest limit a device observed of a record (`at`; `until` null: no known end;
--   `readable`: the reading worked beside it).
-- - `hub.subscription_state_adopted(owner)` copies what the three tables hold of an owner to the owner's primary
--   first-program record. The newer state wins, so it can run any number of times. A row measured before the record was
--   created is about the record before it when the owner had one (`hub.row_history`, the condition of the index
--   `row_history_credential_former`), and is never shown for the new one.
--
-- The migration copies every owner once. No row is changed or removed in the three tables, so nothing is lost: a row
-- whose record is gone, or that is about a former one, stays where it is.
--
-- The previous hub code runs on this schema unchanged. While it still runs during the roll-out, and after a rollback,
-- it writes the three tables; their triggers copy each write to the record at the commit, so this hub finds it. After a
-- rollback it shows a person's own first-program subscription as it last stored it itself, until the next measurement
-- (at most 15 minutes). During a backup restore (`agent_hub.restoring`) nothing is copied: the backup holds both.
-- A later release drops the triggers, both functions and the three tables.

-- first, as a push of the previous hub code takes them: it cannot write between the copy and the triggers
LOCK TABLE hub.quota_limit, hub.quota_snapshot, hub.quota_unreadable IN SHARE ROW EXCLUSIVE MODE;

ALTER TABLE hub.subscription_quota ADD COLUMN unreadable_since timestamptz NULL;

CREATE TABLE hub.subscription_limit (
  credential_id uuid        PRIMARY KEY REFERENCES hub.credential (id) ON DELETE CASCADE,
  owner_id      uuid        NOT NULL,
  at            timestamptz NOT NULL,
  until         timestamptz NULL,
  readable      boolean     NOT NULL,
  device_id     uuid        NOT NULL,
  fetched_at    timestamptz NOT NULL
);
CREATE INDEX subscription_limit_owner ON hub.subscription_limit (owner_id);

REVOKE ALL ON hub.subscription_limit FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE, DELETE ON hub.subscription_limit TO {writer};

-- every replaced or released limit stays in the row history (E-66), as `hub.quota_limit` keeps it
CREATE TRIGGER subscription_limit_history AFTER UPDATE OR DELETE ON hub.subscription_limit
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('owner', 'owner_id', 'credential_id', '', 'until,readable', '');

CREATE FUNCTION hub.subscription_state_adopted(whose uuid) RETURNS void LANGUAGE plpgsql AS $$
DECLARE
  stored uuid;
  born   timestamptz;
BEGIN
  SELECT c.id, CASE WHEN (
      SELECT 1 FROM hub.row_history h WHERE h.sel_id = whose AND h.table_name = 'credential'
        AND (h.op = 'delete' OR h.old_values ->> 'owner_id' IS NOT NULL OR h.old_values ->> 'is_primary' = 'true')
        AND (h.op <> 'delete' OR h.old_values ->> 'kind' = 'claude_subscription')
      ORDER BY h.row_key ->> 'id' LIMIT 1
    ) IS NULL THEN '-infinity'::timestamptz ELSE c.created_at END
    INTO stored, born
    FROM hub.credential c WHERE c.owner_id = whose AND c.kind = 'claude_subscription' AND c.is_primary;
  IF stored IS NULL THEN
    RETURN;
  END IF;

  -- a refusal wins over the windows, as the previous hub code read them; of the windows those of the device that
  -- measured last count, never a stale row of another device
  INSERT INTO hub.subscription_quota AS q
      (credential_id, owner_id, windows, unreadable, fetched_at, device_id, unreadable_since)
    SELECT stored, whose, r.windows, r.windows IS NULL, r.fetched_at, r.device_id,
      CASE WHEN r.windows IS NULL THEN r.fetched_at END
    FROM (
      SELECT 1 AS place, NULL::jsonb AS windows, u.since AS fetched_at, u.device_id
        FROM hub.quota_unreadable u WHERE u.owner_id = whose AND u.since >= born
      UNION ALL
      SELECT 2, (
          SELECT jsonb_agg(jsonb_build_object(
              'window', s."window",
              'used_percent', s.used_percent,
              'resets_at', to_char(s.resets_at AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS.MS"Z"'),
              'severity', s.severity
            ) ORDER BY s."window" COLLATE "C")
          FROM hub.quota_snapshot s
          WHERE s.owner_id = whose AND s.device_id = n.device_id AND s.fetched_at >= born
        ), n.fetched_at, n.device_id
        FROM (
          SELECT f.fetched_at, f.device_id FROM hub.quota_snapshot f
          WHERE f.owner_id = whose AND f.fetched_at >= born ORDER BY f.fetched_at DESC, f."window" LIMIT 1
        ) n
      ORDER BY place LIMIT 1
    ) r
    ON CONFLICT (credential_id) DO UPDATE SET windows = EXCLUDED.windows, unreadable = EXCLUDED.unreadable,
      fetched_at = EXCLUDED.fetched_at, device_id = EXCLUDED.device_id,
      unreadable_since = CASE WHEN NOT EXCLUDED.unreadable THEN NULL
        WHEN q.unreadable THEN COALESCE(q.unreadable_since, q.fetched_at) ELSE EXCLUDED.fetched_at END
    WHERE q.fetched_at < EXCLUDED.fetched_at
      OR (q.fetched_at = EXCLUDED.fetched_at
        AND (q.windows, q.device_id) IS DISTINCT FROM (EXCLUDED.windows, EXCLUDED.device_id));

  -- of the same observation the earlier end counts: a release only ever brings it forward
  INSERT INTO hub.subscription_limit AS l (credential_id, owner_id, at, until, readable, device_id, fetched_at)
    SELECT stored, whose, o.at, o.until, o.readable, o.device_id, o.fetched_at
    FROM hub.quota_limit o WHERE o.owner_id = whose AND o.at >= born
    ON CONFLICT (credential_id) DO UPDATE SET at = EXCLUDED.at, readable = EXCLUDED.readable,
      until = CASE WHEN l.at = EXCLUDED.at THEN LEAST(l.until, EXCLUDED.until) ELSE EXCLUDED.until END,
      device_id = EXCLUDED.device_id, fetched_at = EXCLUDED.fetched_at
    WHERE l.at < EXCLUDED.at
      OR (l.at = EXCLUDED.at AND LEAST(l.until, EXCLUDED.until) IS DISTINCT FROM l.until);
END
$$;
REVOKE ALL ON FUNCTION hub.subscription_state_adopted(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION hub.subscription_state_adopted(uuid) TO {writer};

CREATE FUNCTION hub.subscription_state_kept() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  PERFORM hub.subscription_state_adopted(NEW.owner_id);
  RETURN NULL;
END
$$;
REVOKE ALL ON FUNCTION hub.subscription_state_kept() FROM PUBLIC;

-- at the commit: one report writes several rows, and only all of them together are its reading
CREATE CONSTRAINT TRIGGER quota_snapshot_by_record AFTER INSERT OR UPDATE ON hub.quota_snapshot
  DEFERRABLE INITIALLY DEFERRED FOR EACH ROW
  WHEN (current_setting('agent_hub.restoring', true) IS DISTINCT FROM 'on')
  EXECUTE FUNCTION hub.subscription_state_kept();
CREATE CONSTRAINT TRIGGER quota_unreadable_by_record AFTER INSERT OR UPDATE ON hub.quota_unreadable
  DEFERRABLE INITIALLY DEFERRED FOR EACH ROW
  WHEN (current_setting('agent_hub.restoring', true) IS DISTINCT FROM 'on')
  EXECUTE FUNCTION hub.subscription_state_kept();
CREATE CONSTRAINT TRIGGER quota_limit_by_record AFTER INSERT OR UPDATE ON hub.quota_limit
  DEFERRABLE INITIALLY DEFERRED FOR EACH ROW
  WHEN (current_setting('agent_hub.restoring', true) IS DISTINCT FROM 'on')
  EXECUTE FUNCTION hub.subscription_state_kept();

SELECT hub.subscription_state_adopted(o.owner_id) FROM (
  SELECT owner_id FROM hub.quota_snapshot
  UNION SELECT owner_id FROM hub.quota_unreadable
  UNION SELECT owner_id FROM hub.quota_limit
) o;
