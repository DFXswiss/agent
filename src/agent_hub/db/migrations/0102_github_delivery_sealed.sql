-- 0102_github_delivery_sealed: a GitHub delivery's routed fields only sealed for the platform key (ADR-798 addendum 1,
-- A1.3a, option A; follow-up of `0100_github_webhooks`; 02-data-model.md section 2.7, 04-crypto.md sections 4.15 and 7).
--
-- `0100_github_webhooks` stored the repository, head commit, pull request number and state of every verified delivery
-- in the clear. From this migration on the hub keeps them only as one HPKE ciphertext to the platform key of `epoch`
-- (`sealed`), which only the platform devices open; the hub stores no repository, commit or pull request.
--
-- - `epoch`, `sealed`: new, both set or both NULL (a delivery that names nothing to route by, or one received while
--   no epoch of the platform key was certified).
-- - The four clear columns stay (additive: the previous hub code starts on this schema; while it still runs during a
--   rollout or a rollback its writes of a delivery fail on the constraint below and are answered 503, and the slow
--   fallback poll covers what they would have told), but a constraint refuses any
--   value in them for every row written or changed from now on. It is `NOT VALID`: rows stored before keep their values
--   until the job `webhooks.seal` seals them for the newest certified epoch and empties the clear columns in the same
--   statement - the information is kept, sealed, never deleted (E-66).
-- - The writer may update exactly the columns the sealing touches.

ALTER TABLE hub.github_delivery
  ADD COLUMN epoch  integer CHECK (epoch >= 1),
  ADD COLUMN sealed text    CHECK (octet_length(sealed) BETWEEN 1 AND 1024 AND sealed ~ '^[A-Za-z0-9_-]+$'),
  ADD CONSTRAINT github_delivery_sealed_pair CHECK ((epoch IS NULL) = (sealed IS NULL));

ALTER TABLE hub.github_delivery
  ADD CONSTRAINT github_delivery_no_clear_fields
    CHECK (repo IS NULL AND head_sha IS NULL AND number IS NULL AND state IS NULL) NOT VALID;

CREATE INDEX github_delivery_clear ON hub.github_delivery (seq)
  WHERE repo IS NOT NULL OR head_sha IS NOT NULL OR number IS NOT NULL OR state IS NOT NULL;

GRANT UPDATE (epoch, sealed, repo, head_sha, number, state) ON hub.github_delivery TO {writer};
