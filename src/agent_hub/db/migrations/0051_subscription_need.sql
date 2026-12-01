-- 0051_subscription_need: what a subscription needs before it can be measured again (05-runner.md section 10.6a;
-- 02-data-model.md section 2.7; 2026-12-01).
--
-- The device that measures a subscription sends its need with the readings: the cause (`token_expiring`,
-- `token_expired`, `token_refused`, `renewal_failed`) and what stops the platform (`mailbox_missing`, `human_check`,
-- `login_failed`, `manual`; NULL: the platform logs it in again by itself). One row per record - a further
-- subscription, or the primary record of its owner - while the subscription needs something: `since` stays while the
-- row exists, the newer report wins, a report without a need removes the row. The row goes with its record.
-- A new blocker notifies the owner (`subscription.attention`, an account-level notification).
--
-- Every change is additive: the previous hub code starts on this schema and never reads the table.

CREATE TABLE hub.subscription_need (
  credential_id uuid        PRIMARY KEY REFERENCES hub.credential (id) ON DELETE CASCADE,
  owner_id      uuid        NOT NULL,
  cause         text        NOT NULL
    CHECK (cause IN ('token_expiring', 'token_expired', 'token_refused', 'renewal_failed')),
  blocker       text        NULL CHECK (blocker IN ('mailbox_missing', 'human_check', 'login_failed', 'manual')),
  since         timestamptz NOT NULL,
  fetched_at    timestamptz NOT NULL,
  device_id     uuid        NOT NULL,
  CHECK (since <= fetched_at)
);
CREATE INDEX subscription_need_owner ON hub.subscription_need (owner_id);

REVOKE ALL ON hub.subscription_need FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE, DELETE ON hub.subscription_need TO {writer};

ALTER TABLE hub.notification DROP CONSTRAINT notification_kind_check;
ALTER TABLE hub.notification ADD CONSTRAINT notification_kind_check CHECK (kind IN (
  'whiteboard.entry', 'task.idle', 'task.failed', 'task.attention', 'invite.accepted', 'rotation.required',
  'agent.account_change', 'org.admitted', 'operator.request', 'device.needed', 'model.switched',
  'prompt.waiting_for_device', 'support.release', 'support.access', 'support.people', 'subscription.attention'))
  NOT VALID;
ALTER TABLE hub.notification DROP CONSTRAINT notification_org_check;
ALTER TABLE hub.notification ADD CONSTRAINT notification_org_check
  CHECK ((org_id IS NULL) = (kind IN ('agent.account_change', 'operator.request', 'subscription.attention'))) NOT VALID;
