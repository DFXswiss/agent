-- 0101_github_delivery_sealed: a GitHub delivery's routed fields only sealed for the platform key (ADR-798 addendum 1
-- A1.3a; 02-data-model.md section 2.7, 04-crypto.md sections 4.15 and 7).
--
-- `0100_github_webhooks` kept each delivery's repository, head commit, pull request number and state in the clear,
-- which 04-crypto.md section 7 does not allow the hub. From now on the hub keeps them only as `sealed`: HPKE to the
-- certificate of `epoch` of the platform key (`hub.platform_key`), opened by the platform devices that read the feed;
-- both NULL when no epoch is certified or the delivery names nothing to route by.
--
-- The four plaintext columns are dropped: the deliveries stored before stay in the feed with their event, action and
-- times only, which a device routes as an event that names nothing (the slow fallback poll covers what they changed).
-- `DROP COLUMN` only hides a column and the table is append-only (its rows are never rewritten), so the migration then
-- rewrites the table (`CLUSTER`, in this transaction, under a short exclusive lock of a small table): the new files hold
-- no dropped value. The old values are still in the write-ahead log and in physical backups taken before; they age out
-- with them. A hub of the previous code that still writes the dropped columns during the rollout gets its insert
-- refused; GitHub's delivery is then answered with an error and the fallback covers it too. The grants stay as they
-- are (no DELETE).

ALTER TABLE hub.github_delivery
  ADD COLUMN epoch integer CHECK (epoch >= 1),
  ADD COLUMN sealed text CHECK (octet_length(sealed) BETWEEN 1 AND 1024 AND sealed ~ '^[A-Za-z0-9_-]+$'),
  ADD CONSTRAINT github_delivery_sealed_pair CHECK ((epoch IS NULL) = (sealed IS NULL)),
  DROP COLUMN repo,
  DROP COLUMN head_sha,
  DROP COLUMN number,
  DROP COLUMN state;

CLUSTER hub.github_delivery USING github_delivery_pkey;
ALTER TABLE hub.github_delivery SET WITHOUT CLUSTER;
