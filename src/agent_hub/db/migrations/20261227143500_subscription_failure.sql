-- 20261227143500_subscription_failure: why the first measurement of a subscription gave no reading
--
-- ADR-1892 section 6d. A subscription is listed, counted and offered only once its measurement has an outcome: a
-- reading (`hub.subscription_quota`, and for a person's first-program record `hub.quota_snapshot` or
-- `hub.quota_unreadable`) or a row here (`agent_hub.subscriptions.outcomes`). The previous hub code runs on this
-- schema unchanged: it neither reads nor writes the table.
--
-- One row per subscription record: `cause` why its newest measurement gave no reading, `failed_at` when, `device_id`
-- the device that tried (null: the hub, because no device reported an outcome in time, cause `no_device`). A reading
-- ends the row; the row goes with its record.

CREATE TABLE hub.subscription_failure (
  credential_id uuid        PRIMARY KEY REFERENCES hub.credential (id) ON DELETE CASCADE,
  owner_id      uuid        NOT NULL,
  cause         text        NOT NULL CHECK (cause IN (
    'rate_limited', 'unreachable', 'provider_error', 'invalid_answer', 'no_windows', 'unopened', 'no_login',
    'no_device'
  )),
  failed_at     timestamptz NOT NULL,
  device_id     uuid        NULL,
  CHECK ((cause = 'no_device') = (device_id IS NULL))
);
CREATE INDEX subscription_failure_owner ON hub.subscription_failure (owner_id);

REVOKE ALL ON hub.subscription_failure FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE, DELETE ON hub.subscription_failure TO {writer};

-- every replaced or ended failure stays in the row history (E-66), as the need of a subscription does
CREATE TRIGGER subscription_failure_history AFTER UPDATE OR DELETE ON hub.subscription_failure
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('owner', 'owner_id', 'credential_id', '', 'cause,device_id', '');
