-- 20261226115432_usage_day: the token use per hour of the clock in one row per day, summed by a job for the two bar charts
-- requires: 0042_subscription_usage
-- requires: 20261212095519_token_usage
--
-- `GET /v1/orgs/{{org}}/usage/hours` and `GET /v1/me/subscriptions/usage/hours` answer per hour of a span of up to 92
-- days. They summed the five-minute rows of `hub.token_usage` and `hub.subscription_usage` on each request, a read
-- that grows with the use of all people (ADR-2880, ADR-1191).
--
-- The day tables: `h0` to `h23` are the tokens (the sum of the four token counts) of the 24 hours from `day` 00:00
-- UTC plus `minute` on. A viewer's hours begin at one of twelve minutes (0 to 55 in steps of 5), so each hour of any
-- clock is one stored figure. `token_usage_person_day` and `token_usage_access_day` hold them per organization and
-- person, and per organization and access kind; `subscription_usage_org_day` per subscription and organization of the
-- session, `subscription_usage_person_day` per person, subscription and organization.
--
-- `usage_day_fill`: one row per source, which hours are in its day rows (from `folded_from` to `folded_to`) and where
-- the past ends (`fill_to`). No row: none is. The job `subscriptions.sum_usage_days`
-- (`agent_hub.subscriptions.usagedays`) writes the row and sums the past, back to the oldest stored slot, before the
-- hub serves a request, some hours per transaction; then each hour that ended. A reader takes every other hour from
-- the five-minute rows, so its figures are the same before, during and after that. This migration sums nothing itself:
-- its statement would grow with the stored use.
--
-- `token_usage_late`, `subscription_usage_late`: what a write added to an hour that is summed already. The triggers
-- below insert the difference, for every writer: this release's code, the previous hub code, which runs on this
-- schema unchanged, and a write by hand. The job moves these rows into the day rows; a reader adds those still here.
-- A push never writes a day row itself: that row is shared by every session of a person or an organization, so
-- unrelated pushes would wait for each other and could deadlock.
--
-- A writer holds the shared transaction lock of its row's hour and reads the row of `usage_day_fill` after it; the
-- job sums an hour only under the exclusive lock, which it only tries. So a row is counted either by the sum or as a
-- late row, never by both or by none. A restore takes no such lock: it writes every hour in one transaction, no hour
-- is summed there, and no job of the restored hub runs beside it (no export carries these tables).
--
-- A figure may be below zero for a moment only inside the job's own transaction, so the tables have no check on it.
-- The triggers count a row by its keys as they are now: no writer changes the keys of a stored row.
--
-- Locks: a trigger and a foreign key take SHARE ROW EXCLUSIVE on their table, which waits for its open writers and
-- holds new ones, not readers, until the migrations commit. The three tables are locked at once and in the order in
-- which a push writes them, so a push that runs beside this file waits for it or is waited for, never both. All of it
-- lies within the runner's `lock_timeout`; the statements after the lock change the catalog alone and read no row.
-- IDs, times and numbers only.

LOCK TABLE hub.token_usage, hub.subscription_usage, hub.credential IN SHARE ROW EXCLUSIVE MODE;

CREATE TABLE hub.token_usage_person_day (
  org_id  uuid     NOT NULL,
  user_id uuid     NOT NULL,
  minute  smallint NOT NULL CHECK (minute BETWEEN 0 AND 55 AND minute % 5 = 0),
  day     date     NOT NULL,
  h0  bigint NOT NULL,
  h1  bigint NOT NULL,
  h2  bigint NOT NULL,
  h3  bigint NOT NULL,
  h4  bigint NOT NULL,
  h5  bigint NOT NULL,
  h6  bigint NOT NULL,
  h7  bigint NOT NULL,
  h8  bigint NOT NULL,
  h9  bigint NOT NULL,
  h10 bigint NOT NULL,
  h11 bigint NOT NULL,
  h12 bigint NOT NULL,
  h13 bigint NOT NULL,
  h14 bigint NOT NULL,
  h15 bigint NOT NULL,
  h16 bigint NOT NULL,
  h17 bigint NOT NULL,
  h18 bigint NOT NULL,
  h19 bigint NOT NULL,
  h20 bigint NOT NULL,
  h21 bigint NOT NULL,
  h22 bigint NOT NULL,
  h23 bigint NOT NULL,
  PRIMARY KEY (org_id, minute, day, user_id)
);

CREATE TABLE hub.token_usage_access_day (
  org_id  uuid     NOT NULL,
  access  text     NOT NULL
                   CHECK (access IN ('pool', 'shared', 'own_subscription', 'own_key', 'platform', 'unknown')),
  minute  smallint NOT NULL CHECK (minute BETWEEN 0 AND 55 AND minute % 5 = 0),
  day     date     NOT NULL,
  h0  bigint NOT NULL,
  h1  bigint NOT NULL,
  h2  bigint NOT NULL,
  h3  bigint NOT NULL,
  h4  bigint NOT NULL,
  h5  bigint NOT NULL,
  h6  bigint NOT NULL,
  h7  bigint NOT NULL,
  h8  bigint NOT NULL,
  h9  bigint NOT NULL,
  h10 bigint NOT NULL,
  h11 bigint NOT NULL,
  h12 bigint NOT NULL,
  h13 bigint NOT NULL,
  h14 bigint NOT NULL,
  h15 bigint NOT NULL,
  h16 bigint NOT NULL,
  h17 bigint NOT NULL,
  h18 bigint NOT NULL,
  h19 bigint NOT NULL,
  h20 bigint NOT NULL,
  h21 bigint NOT NULL,
  h22 bigint NOT NULL,
  h23 bigint NOT NULL,
  PRIMARY KEY (org_id, minute, day, access)
);

CREATE TABLE hub.subscription_usage_org_day (
  credential_id uuid     NOT NULL REFERENCES hub.credential (id) ON DELETE CASCADE,
  org_id        uuid     NOT NULL,
  minute        smallint NOT NULL CHECK (minute BETWEEN 0 AND 55 AND minute % 5 = 0),
  day           date     NOT NULL,
  h0  bigint NOT NULL,
  h1  bigint NOT NULL,
  h2  bigint NOT NULL,
  h3  bigint NOT NULL,
  h4  bigint NOT NULL,
  h5  bigint NOT NULL,
  h6  bigint NOT NULL,
  h7  bigint NOT NULL,
  h8  bigint NOT NULL,
  h9  bigint NOT NULL,
  h10 bigint NOT NULL,
  h11 bigint NOT NULL,
  h12 bigint NOT NULL,
  h13 bigint NOT NULL,
  h14 bigint NOT NULL,
  h15 bigint NOT NULL,
  h16 bigint NOT NULL,
  h17 bigint NOT NULL,
  h18 bigint NOT NULL,
  h19 bigint NOT NULL,
  h20 bigint NOT NULL,
  h21 bigint NOT NULL,
  h22 bigint NOT NULL,
  h23 bigint NOT NULL,
  PRIMARY KEY (credential_id, minute, day, org_id)
);

CREATE TABLE hub.subscription_usage_person_day (
  user_id       uuid     NOT NULL,
  credential_id uuid     NOT NULL REFERENCES hub.credential (id) ON DELETE CASCADE,
  org_id        uuid     NOT NULL,
  minute        smallint NOT NULL CHECK (minute BETWEEN 0 AND 55 AND minute % 5 = 0),
  day           date     NOT NULL,
  h0  bigint NOT NULL,
  h1  bigint NOT NULL,
  h2  bigint NOT NULL,
  h3  bigint NOT NULL,
  h4  bigint NOT NULL,
  h5  bigint NOT NULL,
  h6  bigint NOT NULL,
  h7  bigint NOT NULL,
  h8  bigint NOT NULL,
  h9  bigint NOT NULL,
  h10 bigint NOT NULL,
  h11 bigint NOT NULL,
  h12 bigint NOT NULL,
  h13 bigint NOT NULL,
  h14 bigint NOT NULL,
  h15 bigint NOT NULL,
  h16 bigint NOT NULL,
  h17 bigint NOT NULL,
  h18 bigint NOT NULL,
  h19 bigint NOT NULL,
  h20 bigint NOT NULL,
  h21 bigint NOT NULL,
  h22 bigint NOT NULL,
  h23 bigint NOT NULL,
  PRIMARY KEY (user_id, minute, day, credential_id, org_id)
);
CREATE INDEX subscription_usage_person_day_credential ON hub.subscription_usage_person_day (credential_id);

CREATE TABLE hub.token_usage_late (
  id      bigint      GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  slot    timestamptz NOT NULL,
  org_id  uuid        NOT NULL,
  user_id uuid        NOT NULL,
  access  text        NOT NULL,
  tokens  bigint      NOT NULL
);
CREATE INDEX token_usage_late_org ON hub.token_usage_late (org_id, slot);

CREATE TABLE hub.subscription_usage_late (
  id            bigint      GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  slot          timestamptz NOT NULL,
  credential_id uuid        NOT NULL REFERENCES hub.credential (id) ON DELETE CASCADE,
  org_id        uuid        NOT NULL,
  user_id       uuid        NOT NULL,
  tokens        bigint      NOT NULL
);
CREATE INDEX subscription_usage_late_credential ON hub.subscription_usage_late (credential_id, slot);
CREATE INDEX subscription_usage_late_user ON hub.subscription_usage_late (user_id, slot);

CREATE TABLE hub.usage_day_fill (
  source      text        PRIMARY KEY CHECK (source IN ('token_usage', 'subscription_usage')),
  folded_from timestamptz NOT NULL CHECK (extract(epoch FROM folded_from) % 3600 = 0),
  folded_to   timestamptz NOT NULL CHECK (extract(epoch FROM folded_to) % 3600 = 0),
  fill_to     timestamptz NOT NULL CHECK (extract(epoch FROM fill_to) % 3600 = 0),
  CHECK (fill_to <= folded_from AND folded_from <= folded_to)
);

CREATE FUNCTION hub.token_usage_late() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
  d_tokens bigint := NEW.input_tokens + NEW.output_tokens + NEW.cache_read_tokens + NEW.cache_write_tokens;
BEGIN
  IF TG_OP = 'UPDATE' THEN
    d_tokens := d_tokens
      - (OLD.input_tokens + OLD.output_tokens + OLD.cache_read_tokens + OLD.cache_write_tokens);
  END IF;
  IF d_tokens = 0 THEN
    RETURN NULL;
  END IF;
  IF current_setting('agent_hub.restoring', true) IS DISTINCT FROM 'on' THEN
    PERFORM pg_advisory_xact_lock_shared(
      hashtext('hub.usage_day.token_usage'), floor(extract(epoch FROM NEW.slot) / 3600)::integer);
  END IF;
  INSERT INTO hub.token_usage_late (slot, org_id, user_id, access, tokens)
    SELECT NEW.slot, NEW.org_id, NEW.user_id, NEW.access, d_tokens FROM hub.usage_day_fill f
    WHERE f.source = 'token_usage' AND NEW.slot >= f.folded_from AND NEW.slot < f.folded_to;
  RETURN NULL;
END
$$;
REVOKE ALL ON FUNCTION hub.token_usage_late() FROM PUBLIC;
CREATE TRIGGER token_usage_late AFTER INSERT OR UPDATE ON hub.token_usage
  FOR EACH ROW EXECUTE FUNCTION hub.token_usage_late();
ALTER TABLE hub.token_usage ENABLE ALWAYS TRIGGER token_usage_late;

CREATE FUNCTION hub.subscription_usage_late() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
  d_tokens bigint := NEW.input_tokens + NEW.output_tokens + NEW.cache_read_tokens + NEW.cache_write_tokens;
BEGIN
  IF TG_OP = 'UPDATE' THEN
    d_tokens := d_tokens
      - (OLD.input_tokens + OLD.output_tokens + OLD.cache_read_tokens + OLD.cache_write_tokens);
  END IF;
  IF d_tokens = 0 THEN
    RETURN NULL;
  END IF;
  IF current_setting('agent_hub.restoring', true) IS DISTINCT FROM 'on' THEN
    PERFORM pg_advisory_xact_lock_shared(
      hashtext('hub.usage_day.subscription_usage'), floor(extract(epoch FROM NEW.slot) / 3600)::integer);
  END IF;
  INSERT INTO hub.subscription_usage_late (slot, credential_id, org_id, user_id, tokens)
    SELECT NEW.slot, NEW.credential_id, NEW.org_id, NEW.user_id, d_tokens FROM hub.usage_day_fill f
    WHERE f.source = 'subscription_usage' AND NEW.slot >= f.folded_from AND NEW.slot < f.folded_to;
  RETURN NULL;
END
$$;
REVOKE ALL ON FUNCTION hub.subscription_usage_late() FROM PUBLIC;
CREATE TRIGGER subscription_usage_late AFTER INSERT OR UPDATE ON hub.subscription_usage
  FOR EACH ROW EXECUTE FUNCTION hub.subscription_usage_late();
ALTER TABLE hub.subscription_usage ENABLE ALWAYS TRIGGER subscription_usage_late;

REVOKE ALL ON hub.token_usage_person_day, hub.token_usage_access_day, hub.subscription_usage_org_day,
  hub.subscription_usage_person_day, hub.token_usage_late, hub.subscription_usage_late, hub.usage_day_fill FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.token_usage_person_day, hub.token_usage_access_day, hub.subscription_usage_org_day,
  hub.subscription_usage_person_day, hub.usage_day_fill TO {writer};
GRANT SELECT, INSERT, DELETE ON hub.token_usage_late, hub.subscription_usage_late TO {writer};
