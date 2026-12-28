-- 20261227160000_subscription_org_use: a person holds further subscriptions of both programs, and an organization's serve it by their use mirror (ADR-1882)
-- requires: 20261224093007_org_program_subscriptions
-- requires: 20261221110000_subscription_transfer
--
-- `credential_primary_check`: a person's `openai_subscription` record may be primary or not, like its
-- `claude_subscription` records; until now only an organization held further ones. The check only admits more than
-- before, so every stored row passes, and the previous hub code runs on this schema unchanged: it writes no such record.
-- It is replaced in one statement, so the table is read once. No stored record changes its mark.
--
-- ADR-1882 as amended on 2026-12-27 (owner order: both programs alike): one statement releases the subscriptions of both
-- programs by their use mirror `hub.subscription_use` (`agent_hub.subscriptions.shared.RELEASED`). An organization's
-- subscriptions of the second program had no mirror, because they were released by a statement of their own that read
-- only who owns the record.
--
-- Backfill: every subscription of the second program an organization owns now gets the mirror that says what holds for
-- it today: no pool, its own organization alone. Production holds four such records. No record of the first program is
-- changed: one without a mirror is measured only, as its admin chose, and stays so.
--
-- The trigger `credential_org_use` writes the same mirror when a subscription of the second program becomes an
-- organization's - stored new or moved to it - and has none. A client that names a use replaces or removes it in the
-- same transaction (`agent_hub.subscriptions.store.set_use`). The previous hub code writes through the trigger as well,
-- so a record it stores during the roll-out has its mirror; that code reads no mirror of the second program, so it runs
-- on this schema unchanged. During a backup restore (`agent_hub.restoring`) the mirrors come from the backup.
--
-- It leaves the first program out: a runner from before this change refuses its further record whose sealed body names
-- no use, so a mirror nobody sealed would order sessions on it that such a runner cannot serve. The clients and the
-- logins seal the use of an organization's record of the first program themselves and the hub mirrors what they sealed.
-- Every runner opens an organization's record of the second program without one.

ALTER TABLE hub.credential
  DROP CONSTRAINT credential_primary_check,
  ADD CONSTRAINT credential_primary_check CHECK (
    is_primary
    OR kind IN ('github', 'claude_subscription', 'openai_subscription', 'mailbox', 'personal_rules')
  );

INSERT INTO hub.subscription_use (credential_id, owner_id, pool, orgs, set_at)
  SELECT c.id, c.owner_id, false, jsonb_build_array(c.owner_id::text), now() FROM hub.credential c
  WHERE c.kind = 'openai_subscription' AND c.owner_kind = 'org'
  ON CONFLICT (credential_id) DO NOTHING;

CREATE FUNCTION hub.credential_org_use() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF current_setting('agent_hub.restoring', true) IS DISTINCT FROM 'on' THEN
    INSERT INTO hub.subscription_use (credential_id, owner_id, pool, orgs, set_at)
      VALUES (NEW.id, NEW.owner_id, false, jsonb_build_array(NEW.owner_id::text), NEW.updated_at)
      ON CONFLICT (credential_id) DO NOTHING;
  END IF;
  RETURN NULL;
END
$$;
REVOKE ALL ON FUNCTION hub.credential_org_use() FROM PUBLIC;

CREATE TRIGGER credential_org_use_insert AFTER INSERT ON hub.credential FOR EACH ROW
  WHEN (NEW.owner_kind = 'org' AND NEW.kind = 'openai_subscription')
  EXECUTE FUNCTION hub.credential_org_use();
CREATE TRIGGER credential_org_use_move AFTER UPDATE OF owner_id ON hub.credential FOR EACH ROW
  WHEN (NEW.owner_kind = 'org' AND NEW.owner_id IS DISTINCT FROM OLD.owner_id AND NEW.kind = 'openai_subscription')
  EXECUTE FUNCTION hub.credential_org_use();
