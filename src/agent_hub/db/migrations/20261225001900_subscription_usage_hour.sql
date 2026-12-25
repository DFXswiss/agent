-- 20261225001900_subscription_usage_hour: the token use of a subscription per UTC hour, person and session, kept by a trigger of subscription_usage
-- requires: 0042_subscription_usage
--
-- `GET /v1/me/subscriptions` names the caller's use of every subscription of other owners in its running five hours and
-- its running week, and the caller's share of everybody's tokens there. It summed the five-minute rows of
-- `hub.subscription_usage` on each request, a read that grows with the use of all people (inventory V10, ADR-1191).
--
-- `subscription_usage_hour`: per subscription, UTC hour, person and session the sums of the rows of
-- `subscription_usage` in that hour and the newest slot among them. The trigger `subscription_usage_hour` adds each
-- insert and each update of those rows, in the same transaction and for every writer: this release's code, the previous
-- hub code, which runs on this schema unchanged, and a backup restore, which fills the table again (no export carries
-- it). The key names the session as the five-minute rows do: a sum per subscription alone would be one row every
-- session's push writes, so unrelated pushes would wait for each other and could deadlock.
--
-- `subscription_usage_hour_fill`: one row, from which hour on the sums are complete (`filled_from`) and where the
-- back-fill ends (`filled_to`). No row: it has not started, and no hour counts as complete. The job
-- `subscriptions.fill_usage_hours` (`agent_hub.subscriptions.usagehours`) writes the row and then sums one hour per
-- transaction, backwards; a reader takes an hour before `filled_from` from the five-minute rows, so its figures are the
-- same before, during and after the back-fill. This migration sums nothing itself: its statement would grow with the
-- stored use.
--
-- An hour the back-fill has not reached: a writer holds the shared transaction lock of that hour, and the back-fill
-- sums it only under the exclusive one, so a row is counted either by the sum or by its trigger, never by both or by
-- none. The back-fill only tries its lock and never waits for a writer. A restore takes no such lock: it writes every
-- hour in one transaction, and no job of the restored hub runs beside it.
--
-- IDs, times and numbers only.

CREATE TABLE hub.subscription_usage_hour (
  credential_id      uuid        NOT NULL REFERENCES hub.credential (id) ON DELETE CASCADE,
  hour               timestamptz NOT NULL CHECK (extract(epoch FROM hour) % 3600 = 0),
  user_id            uuid        NOT NULL,
  session_id         uuid        NOT NULL,
  last_slot          timestamptz NOT NULL,
  requests           bigint      NOT NULL CHECK (requests >= 0),
  input_tokens       bigint      NOT NULL CHECK (input_tokens >= 0),
  output_tokens      bigint      NOT NULL CHECK (output_tokens >= 0),
  cache_read_tokens  bigint      NOT NULL CHECK (cache_read_tokens >= 0),
  cache_write_tokens bigint      NOT NULL CHECK (cache_write_tokens >= 0),
  PRIMARY KEY (credential_id, hour, user_id, session_id)
);
CREATE INDEX subscription_usage_hour_user ON hub.subscription_usage_hour (user_id, credential_id, hour);

CREATE TABLE hub.subscription_usage_hour_fill (
  id          smallint    PRIMARY KEY CHECK (id = 1),
  filled_from timestamptz NOT NULL,
  filled_to   timestamptz NOT NULL,
  CHECK (filled_from >= filled_to)
);

CREATE FUNCTION hub.subscription_usage_hour() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
  at timestamptz := date_bin(interval '1 hour', NEW.slot, timestamptz '2000-01-01 00:00:00+00');
  d_requests bigint := NEW.requests;
  d_input bigint := NEW.input_tokens;
  d_output bigint := NEW.output_tokens;
  d_read bigint := NEW.cache_read_tokens;
  d_write bigint := NEW.cache_write_tokens;
BEGIN
  IF TG_OP = 'UPDATE' THEN
    d_requests := d_requests - OLD.requests;
    d_input := d_input - OLD.input_tokens;
    d_output := d_output - OLD.output_tokens;
    d_read := d_read - OLD.cache_read_tokens;
    d_write := d_write - OLD.cache_write_tokens;
  END IF;
  IF current_setting('agent_hub.restoring', true) IS DISTINCT FROM 'on' AND at < coalesce(
      (SELECT f.filled_from FROM hub.subscription_usage_hour_fill f WHERE f.id = 1), 'infinity') THEN
    PERFORM pg_advisory_xact_lock_shared(
      hashtext('hub.subscription_usage_hour'), (extract(epoch FROM at) / 3600)::integer);
  END IF;
  INSERT INTO hub.subscription_usage_hour AS h (credential_id, hour, user_id, session_id, last_slot,
    requests, input_tokens, output_tokens, cache_read_tokens, cache_write_tokens)
  VALUES (NEW.credential_id, at, NEW.user_id, NEW.session_id, NEW.slot,
    NEW.requests, NEW.input_tokens, NEW.output_tokens, NEW.cache_read_tokens, NEW.cache_write_tokens)
  ON CONFLICT (credential_id, hour, user_id, session_id) DO UPDATE SET
    last_slot = greatest(h.last_slot, EXCLUDED.last_slot),
    requests = h.requests + d_requests,
    input_tokens = h.input_tokens + d_input,
    output_tokens = h.output_tokens + d_output,
    cache_read_tokens = h.cache_read_tokens + d_read,
    cache_write_tokens = h.cache_write_tokens + d_write;
  RETURN NULL;
END
$$;
REVOKE ALL ON FUNCTION hub.subscription_usage_hour() FROM PUBLIC;
CREATE TRIGGER subscription_usage_hour AFTER INSERT OR UPDATE ON hub.subscription_usage
  FOR EACH ROW EXECUTE FUNCTION hub.subscription_usage_hour();
ALTER TABLE hub.subscription_usage ENABLE ALWAYS TRIGGER subscription_usage_hour;

REVOKE ALL ON hub.subscription_usage_hour, hub.subscription_usage_hour_fill FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE, DELETE ON hub.subscription_usage_hour TO {writer};
GRANT SELECT, INSERT, UPDATE ON hub.subscription_usage_hour_fill TO {writer};
