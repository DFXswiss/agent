-- 20261223200000_subscription_address: the address of a subscription sealed for the members of each organization whose members may see a row of it (ADR-1892 section 6c)
--
-- ADR-1892 section 6c as amended on 2026-12-23: a subscription record carries its e-mail address sealed for the
-- members of each organization whose members may see a row of it (04-crypto.md section 4.4d), one per record and
-- organization. The hub never deletes (KONZEPT E-66), so the table only grows: a write appends a row, and a person's
-- login with a new account appends a row without `sealed` for every organization of the record (cleared, `reason`
-- `login`). The current address of a record in an organization is its row with the highest `id`
-- (`agent_hub.subscriptions.addresses.CURRENT`), found by `subscription_address_current` in one index probe per
-- record. `record_id` names the record of `hub.credential` it belongs to without a foreign key: a removed record
-- keeps its history, as its usage rows do. An older hub never reads the table.

CREATE TABLE hub.subscription_address (
  id         bigint      GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  record_id  uuid        NOT NULL,
  org_id     uuid        NOT NULL,
  epoch      integer     NULL CHECK (epoch IS NULL OR epoch >= 1),
  sealed     text        NULL CHECK (sealed IS NULL OR length(sealed) = 496),
  reason     text        NOT NULL CHECK (reason IN ('written', 'login')),
  author_id  uuid        NULL,
  written_at timestamptz NOT NULL,
  CHECK ((reason = 'written') = (sealed IS NOT NULL)),
  CHECK ((sealed IS NULL) = (epoch IS NULL)),
  CHECK ((sealed IS NULL) = (author_id IS NULL))
);

CREATE INDEX subscription_address_current ON hub.subscription_address (record_id, org_id, id DESC);

REVOKE ALL ON hub.subscription_address FROM PUBLIC;
GRANT SELECT, INSERT ON hub.subscription_address TO {writer};

CREATE TRIGGER subscription_address_no_change BEFORE UPDATE OR DELETE ON hub.subscription_address
  FOR EACH ROW EXECUTE FUNCTION hub.refuse_change();
CREATE TRIGGER subscription_address_no_truncate BEFORE TRUNCATE ON hub.subscription_address
  FOR EACH STATEMENT EXECUTE FUNCTION hub.refuse_change();
ALTER TABLE hub.subscription_address ENABLE ALWAYS TRIGGER subscription_address_no_change;
ALTER TABLE hub.subscription_address ENABLE ALWAYS TRIGGER subscription_address_no_truncate;
