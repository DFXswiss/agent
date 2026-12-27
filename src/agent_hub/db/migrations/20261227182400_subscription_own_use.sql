-- 20261227182400_subscription_own_use: no subscription is a primary one; what a record serves is a use of it (ADR-1882, ADR-1892)
-- requires: 20261224093007_org_program_subscriptions
-- requires: 20261227125214_credential_update_history
--
-- Owner decision of 2026-12-27: the notion of a primary subscription does not exist. Every subscription record of either
-- program, of a person or of an organization, is an equal record named by its own ID. What the mark
-- `hub.credential.is_primary` meant for the kinds `claude_subscription` and `openai_subscription` is stored as what it is:
--
-- - `hub.subscription_own_use`: a row says that the record serves its owner's own sessions. Several records of one owner
--   may have it. Where a form names an owner and no record, the record that has held the use longest is meant (then the
--   lowest ID): `hub.subscription_unnamed()` is that one rule.
-- - `hub.subscription_limit`: the newest limit a measuring device observed, by record (`hub.quota_limit` kept it by owner).
-- - the newest reading of every record is a row of `hub.subscription_quota`, and its limits of `hub.access_limit` stand
--   under its ID; the keys `own:<owner>` and `own:<family>:<owner>` are written no more.
--
-- What is stored is taken over and nothing is lost: every marked record gets the use, dated from its creation; an
-- organization's other records of the second program, which serve its sessions already, get it dated now, so the record
-- that was marked stays the first of them. `hub.subscription_records_adopted()` copies the readings, observed limits and
-- open limits kept by owner to the record. The rows it copies from stay (rule E-66 of KONZEPT). No sealed record, no
-- version and no order of a session is written, so every session stays on the subscription it runs on.
--
-- The previous hub code runs on this schema while a release is rolled out. It finds an owner's record only by the mark, so
-- the mark stays for one release and follows the use: `subscription_own_use_mark` sets it on exactly the record the rule
-- names, and `credential_own_use` gives the use to a record the previous code stores or moves. The hub of this release
-- reads and writes no mark of these kinds. At its start it calls `hub.subscription_records_adopted()` for what the previous
-- code wrote since the last call (`hub.subscription_adoption`; before the first one since this migration), so no row is
-- looked at twice. The next release clears the marks and drops both triggers, the functions of the copy and that table.

CREATE TABLE hub.subscription_own_use (
  credential_id uuid        PRIMARY KEY REFERENCES hub.credential (id) ON DELETE CASCADE,
  owner_id      uuid        NOT NULL,
  kind          text        NOT NULL CHECK (kind IN ('claude_subscription', 'openai_subscription')),
  since         timestamptz NOT NULL
);
CREATE INDEX subscription_own_use_owner ON hub.subscription_own_use (owner_id, kind, since, credential_id);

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

-- one row: up to when what the previous hub code kept by owner is copied to the record; none before the first start
CREATE TABLE hub.subscription_adoption (
  id smallint    PRIMARY KEY CHECK (id = 1),
  at timestamptz NOT NULL
);

REVOKE ALL ON hub.subscription_own_use, hub.subscription_limit, hub.subscription_adoption FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE, DELETE ON hub.subscription_own_use, hub.subscription_limit TO {writer};
GRANT SELECT, INSERT, UPDATE ON hub.subscription_adoption TO {writer};

CREATE TRIGGER subscription_own_use_history AFTER UPDATE OR DELETE ON hub.subscription_own_use
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('owner', 'owner_id', 'credential_id', '', '', '');
CREATE TRIGGER subscription_limit_history AFTER UPDATE OR DELETE ON hub.subscription_limit
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('owner', 'owner_id', 'credential_id', '', 'until,readable', '');

-- the one record a form without an ID means: the own use held longest, then the lowest ID
CREATE FUNCTION hub.subscription_unnamed(owner uuid, program text) RETURNS uuid LANGUAGE sql STABLE AS $$
  SELECT u.credential_id FROM hub.subscription_own_use u WHERE u.owner_id = $1 AND u.kind = $2
    ORDER BY u.since, u.credential_id LIMIT 1
$$;
REVOKE ALL ON FUNCTION hub.subscription_unnamed(uuid, text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION hub.subscription_unnamed(uuid, text) TO {writer};

-- the record a row the previous hub code kept by owner at `written` belongs to: the one it means now, unless an own use of
-- the owner ended since then - the row then belongs to another record, or to one that is gone, and is copied to none
CREATE FUNCTION hub.subscription_meant(owner uuid, program text, written timestamptz) RETURNS uuid LANGUAGE sql STABLE
AS $$
  SELECT hub.subscription_unnamed($1, $2) WHERE NOT EXISTS (
    SELECT 1 FROM hub.row_history h WHERE h.table_name = 'subscription_own_use' AND h.changed_at >= $3
      AND h.old_values ->> 'owner_id' = $1::text AND h.old_values ->> 'kind' = $2)
$$;
REVOKE ALL ON FUNCTION hub.subscription_meant(uuid, text, timestamptz) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION hub.subscription_meant(uuid, text, timestamptz) TO {writer};

-- a person's record of the second program may now be stored without the mark, as every other subscription record; every
-- stored row passes, since the check only admits more
ALTER TABLE hub.credential
  DROP CONSTRAINT credential_primary_check,
  ADD CONSTRAINT credential_primary_check CHECK (
    is_primary OR kind IN ('github', 'claude_subscription', 'openai_subscription', 'mailbox', 'personal_rules')
  );

-- an order of the source `own` names its record; the orders stored without one stay and mean the record of the rule
ALTER TABLE hub.session_access
  DROP CONSTRAINT session_access_check1,
  ADD CONSTRAINT session_access_named_check CHECK (key IS NULL OR source IN ('own', 'shared', 'file'));

INSERT INTO hub.subscription_own_use (credential_id, owner_id, kind, since)
  SELECT c.id, c.owner_id, c.kind, CASE WHEN c.is_primary THEN c.created_at ELSE now() END
    FROM hub.credential c
    WHERE (c.kind IN ('claude_subscription', 'openai_subscription') AND c.is_primary)
      OR (c.kind = 'openai_subscription' AND c.owner_kind = 'org');

-- What was kept by owner, by record: the readings and observed limits of a person's first-program subscription, and the
-- limits that still hold under an owner's key, of either program and either kind of owner. Only rows written after
-- `written` are read, so a call at a later start never brings an old reading back, and only while the owner's own uses
-- are those of then, so none reaches another record (`hub.subscription_meant`). Repeating a call changes nothing: a
-- newer row of the record always wins. The number of rows written.
CREATE FUNCTION hub.subscription_records_adopted(written timestamptz) RETURNS bigint LANGUAGE plpgsql AS $$
DECLARE
  part  bigint;
  total bigint := 0;
BEGIN
  -- a refused read marks the reading unreadable; otherwise the windows of the device that measured last
  INSERT INTO hub.subscription_quota AS q (credential_id, owner_id, windows, unreadable, fetched_at, device_id)
    SELECT c.id, c.owner_id, NULL, true, r.since, r.device_id
      FROM hub.quota_unreadable r
      JOIN hub.credential c ON c.id = hub.subscription_meant(r.owner_id, 'claude_subscription', r.since)
      WHERE r.since > written
    ON CONFLICT (credential_id) DO UPDATE SET windows = EXCLUDED.windows, unreadable = EXCLUDED.unreadable,
      fetched_at = EXCLUDED.fetched_at, device_id = EXCLUDED.device_id
      WHERE q.fetched_at < EXCLUDED.fetched_at;
  GET DIAGNOSTICS part = ROW_COUNT;
  total := total + part;
  INSERT INTO hub.subscription_quota AS q (credential_id, owner_id, windows, unreadable, fetched_at, device_id)
    SELECT c.id, c.owner_id,
        jsonb_agg(jsonb_build_object('window', s."window", 'used_percent', s.used_percent, 'severity', s.severity,
          'resets_at', to_char(s.resets_at AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS.MS"Z"')) ORDER BY s."window"),
        false, n.fetched_at, n.device_id
      FROM (SELECT DISTINCT ON (owner_id) owner_id, fetched_at, device_id FROM hub.quota_snapshot
        ORDER BY owner_id, fetched_at DESC, "window") n
      JOIN hub.quota_snapshot s ON s.owner_id = n.owner_id AND s.device_id = n.device_id
      JOIN hub.credential c ON c.id = hub.subscription_meant(n.owner_id, 'claude_subscription', n.fetched_at)
      WHERE n.fetched_at > written
        AND NOT EXISTS (SELECT 1 FROM hub.quota_unreadable r WHERE r.owner_id = n.owner_id)
      GROUP BY c.id, c.owner_id, n.fetched_at, n.device_id
    ON CONFLICT (credential_id) DO UPDATE SET windows = EXCLUDED.windows, unreadable = EXCLUDED.unreadable,
      fetched_at = EXCLUDED.fetched_at, device_id = EXCLUDED.device_id
      WHERE q.fetched_at < EXCLUDED.fetched_at;
  GET DIAGNOSTICS part = ROW_COUNT;
  total := total + part;
  -- of one observation the earlier end wins: a release is written into the row of the observation it ends
  INSERT INTO hub.subscription_limit AS l (credential_id, owner_id, at, until, readable, device_id, fetched_at)
    SELECT c.id, c.owner_id, q.at, q.until, q.readable, q.device_id, q.fetched_at
      FROM hub.quota_limit q
      JOIN hub.credential c ON c.id = hub.subscription_meant(q.owner_id, 'claude_subscription', q.fetched_at)
      WHERE GREATEST(q.fetched_at, q.until) > written
    ON CONFLICT (credential_id) DO UPDATE SET at = EXCLUDED.at, until = EXCLUDED.until, readable = EXCLUDED.readable,
      device_id = EXCLUDED.device_id, fetched_at = EXCLUDED.fetched_at
      WHERE l.at < EXCLUDED.at OR (l.at = EXCLUDED.at AND EXCLUDED.until < COALESCE(l.until, 'infinity'));
  GET DIAGNOSTICS part = ROW_COUNT;
  total := total + part;
  -- a used-up mark outlives a renewal of the same login, so it names no version; every other limit is one of the
  -- version the record has now
  INSERT INTO hub.access_limit (id, access_key, kind, model, identity, at, until, org_id, session_id, device_id,
      created_at, reason)
    SELECT gen_random_uuid(), c.id::text, l.kind, l.model,
        CASE WHEN l.kind <> 'exhausted' THEN c.version::text END, l.at, l.until, l.org_id, l.session_id, l.device_id,
        l.created_at, l.reason
      FROM (SELECT k.*, string_to_array(k.access_key, ':') AS parts FROM hub.access_limit k
        WHERE k.access_key LIKE 'own:%' AND k.ended_at IS NULL AND (k.until IS NULL OR k.until > now())
          AND k.created_at > written) l
      JOIN hub.credential c ON c.id = hub.subscription_meant(l.parts[cardinality(l.parts)]::uuid,
        CASE WHEN cardinality(l.parts) = 2 THEN 'claude' ELSE l.parts[2] END || '_subscription', l.created_at)
      WHERE NOT EXISTS (SELECT 1 FROM hub.access_limit x WHERE x.access_key = c.id::text AND x.kind = l.kind
        AND x.at = l.at AND x.session_id = l.session_id AND x.model IS NOT DISTINCT FROM l.model);
  GET DIAGNOSTICS part = ROW_COUNT;
  RETURN total + part;
END
$$;
REVOKE ALL ON FUNCTION hub.subscription_records_adopted(timestamptz) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION hub.subscription_records_adopted(timestamptz) TO {writer};

DO $$ BEGIN PERFORM hub.subscription_records_adopted('-infinity'); END $$;

-- for the previous hub code only (dropped by the next release): the mark follows the use. A restore, which is alone on the
-- database, inserts the rows and marks as they were exported (`agent_hub.restoring`, 20261214231556_core_pull_claimed).
CREATE FUNCTION hub.subscription_own_use_mark() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
  changed hub.subscription_own_use := CASE WHEN TG_OP = 'DELETE' THEN OLD ELSE NEW END;
  first   uuid := hub.subscription_unnamed(changed.owner_id, changed.kind);
BEGIN
  IF current_setting('agent_hub.restoring', true) = 'on' THEN
    RETURN NULL;
  END IF;
  UPDATE hub.credential SET is_primary = false
    WHERE owner_id = changed.owner_id AND kind = changed.kind AND is_primary AND id IS DISTINCT FROM first;
  -- a record that moves to another owner in the same statement is marked by the use it gets there
  UPDATE hub.credential SET is_primary = true
    WHERE id = first AND owner_id = changed.owner_id AND NOT is_primary;
  RETURN NULL;
END
$$;
REVOKE ALL ON FUNCTION hub.subscription_own_use_mark() FROM PUBLIC;
CREATE TRIGGER subscription_own_use_mark AFTER INSERT OR UPDATE OR DELETE ON hub.subscription_own_use
  FOR EACH ROW EXECUTE FUNCTION hub.subscription_own_use_mark();

-- and a record it stores or moves gets the use the previous code gave it by the mark or by its owner
CREATE FUNCTION hub.credential_own_use() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF current_setting('agent_hub.restoring', true) = 'on' THEN
    RETURN NULL;
  END IF;
  IF TG_OP = 'UPDATE' THEN
    DELETE FROM hub.subscription_own_use WHERE credential_id = NEW.id AND owner_id = OLD.owner_id;
  END IF;
  IF NEW.is_primary OR (NEW.kind = 'openai_subscription' AND NEW.owner_kind = 'org') THEN
    INSERT INTO hub.subscription_own_use (credential_id, owner_id, kind, since)
      VALUES (NEW.id, NEW.owner_id, NEW.kind, now()) ON CONFLICT (credential_id) DO NOTHING;
  END IF;
  RETURN NULL;
END
$$;
REVOKE ALL ON FUNCTION hub.credential_own_use() FROM PUBLIC;
CREATE TRIGGER credential_own_use_stored AFTER INSERT ON hub.credential
  FOR EACH ROW WHEN (NEW.kind IN ('claude_subscription', 'openai_subscription'))
  EXECUTE FUNCTION hub.credential_own_use();
CREATE TRIGGER credential_own_use_moved AFTER UPDATE OF owner_id ON hub.credential
  FOR EACH ROW WHEN (NEW.kind IN ('claude_subscription', 'openai_subscription')
    AND OLD.owner_id IS DISTINCT FROM NEW.owner_id)
  EXECUTE FUNCTION hub.credential_own_use();
