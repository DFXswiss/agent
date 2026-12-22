-- 20261221213000_github_delivery_raw: every GitHub delivery stored completely, in the clear (ADR-1937 W1, rule E-94)
-- requires: 0102_github_delivery_sealed
-- requires: 20261214184152_handoff_failed_count
--
-- `github_delivery_raw`: append-only, one row per delivery the hub accepted (its signature verified with the secret of
-- an active hook, the owner the hook's, its delivery ID new), of every event GitHub sends, also one the code has never
-- seen (ADR-1937 sections 4.2 and 4.4). The body exactly as received, byte for byte, its length and SHA-256; GitHub's
-- delivery headers with the signature (`headers`, an object of lower-case names); the event, the payload's action and
-- the owner and repository it names, in the clear by the owner's decision of 2026-12-21 (E-94; this changes ADR-798
-- A1.3a and 04-crypto.md section 7). `seq` is the hub's order of arrival: one above the highest, taken under a
-- transaction lock, so a row commits in the order of its `seq` and the relay that went past a `seq` never misses an
-- earlier one committed later. The delivery ID is unique: the replay guard. No row is ever changed or deleted (E-66):
-- the writer may only read and insert, and the triggers refuse an update, a delete and a truncate.
--
-- `github_delivery_relay`: the one position of the relay (ADR-1937 section 4.5, `agent_hub.webhooks.relay`), the `seq`
-- of the last stored delivery it handed to the readers of today (the feed `hub.github_delivery`, the pull reader, the
-- hint to the platform devices) after the commit and outside the request; a cursor, moved forward only.
--
-- The event CHECKs of `github_delivery` and `github_delivery_count` admit every event name GitHub sends, also one with
-- digits (`projects_v2_item`) and one longer than 32 characters. They are replaced NOT VALID: every stored row
-- satisfies the narrower pattern they replace, and new rows are checked. The previous hub code runs on this schema
-- unchanged (it never reads the new tables, and every value it writes stays allowed).

CREATE TABLE hub.github_delivery_raw (
  seq          bigint      PRIMARY KEY CHECK (seq > 0),
  delivery_id  text        NOT NULL UNIQUE CHECK (delivery_id ~ '^[A-Za-z0-9-]{1,64}$'),
  hook_id      uuid        NOT NULL,
  event        text        NOT NULL CHECK (event ~ '^[a-z][a-z0-9_]{0,63}$'),
  action       text        CHECK (action ~ '^[a-z][a-z0-9_]{0,63}$'),
  owner        text        CHECK (owner ~ '^[a-z0-9][a-z0-9-]{0,38}$'),
  repository   text        CHECK (repository ~ '^[a-z0-9][a-z0-9-]{0,38}/[a-z0-9._-]{1,100}$'),
  headers      jsonb       NOT NULL CHECK (jsonb_typeof(headers) = 'object'),
  body         bytea       NOT NULL,
  size         integer     NOT NULL CHECK (size = octet_length(body)),
  digest       bytea       NOT NULL CHECK (octet_length(digest) = 32),
  received_at  timestamptz NOT NULL
);
CREATE INDEX github_delivery_raw_received ON hub.github_delivery_raw (received_at);

REVOKE ALL ON hub.github_delivery_raw FROM PUBLIC;
GRANT SELECT, INSERT ON hub.github_delivery_raw TO {writer};

CREATE TRIGGER github_delivery_raw_no_change BEFORE UPDATE OR DELETE ON hub.github_delivery_raw
  FOR EACH ROW EXECUTE FUNCTION hub.refuse_change();
CREATE TRIGGER github_delivery_raw_no_truncate BEFORE TRUNCATE ON hub.github_delivery_raw
  FOR EACH STATEMENT EXECUTE FUNCTION hub.refuse_change();
ALTER TABLE hub.github_delivery_raw ENABLE ALWAYS TRIGGER github_delivery_raw_no_change;
ALTER TABLE hub.github_delivery_raw ENABLE ALWAYS TRIGGER github_delivery_raw_no_truncate;

CREATE TABLE hub.github_delivery_relay (
  id          smallint    PRIMARY KEY CHECK (id = 1),
  seq         bigint      NOT NULL CHECK (seq >= 0),
  relayed_at  timestamptz
);
INSERT INTO hub.github_delivery_relay (id, seq) VALUES (1, 0);

REVOKE ALL ON hub.github_delivery_relay FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.github_delivery_relay TO {writer};

ALTER TABLE hub.github_delivery
  DROP CONSTRAINT github_delivery_event_check,
  ADD CONSTRAINT github_delivery_event_check CHECK (event ~ '^[a-z][a-z0-9_]{0,63}$') NOT VALID;

ALTER TABLE hub.github_delivery_count
  DROP CONSTRAINT github_delivery_count_reason_check,
  ADD CONSTRAINT github_delivery_count_reason_check CHECK (reason ~ '^[a-z][a-z0-9_]{0,63}$') NOT VALID;
