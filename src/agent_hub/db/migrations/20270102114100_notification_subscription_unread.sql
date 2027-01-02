-- 20270102114100_notification_subscription_unread: a person's unread notifications about subscriptions, by an index (ADR-1191)
-- transaction: none
--
-- A device's report that a subscription needs a person (`POST /v1/device/outbox`) reads which notifications about
-- subscriptions that person has not read yet (`agent_hub.subscriptions.need`). The indexes so far lead to every
-- notification the person ever got, and the table is never pruned (KONZEPT E-66). This one holds the unread ones of
-- the kind alone, and a row leaves it once it is read.
--
-- `CREATE INDEX CONCURRENTLY` does not block the writers of the table and cannot run in a transaction block:
-- `agent-hub migrate` runs this file after the transaction of the other pending files, one statement at a time
-- (`agent_hub.db.migrate`). An interrupted build leaves an invalid index and the version unrecorded; the next run drops
-- the index and builds it again. An index holds no data of its own: dropping one removes no row (KONZEPT E-66).

DROP INDEX CONCURRENTLY IF EXISTS hub.notification_subscription_unread;
CREATE INDEX CONCURRENTLY notification_subscription_unread ON hub.notification (recipient_id, ref)
  WHERE kind = 'subscription.attention' AND read_at IS NULL;
