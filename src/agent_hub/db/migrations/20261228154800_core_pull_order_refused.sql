-- 20261228154800_core_pull_order_refused: an order of the guard of open pull requests keeps which refused rows of the test runs its head had (ADR-1517 section 9)
-- requires: 20261221221500_core_pull_order_review2
--
-- A row of the test runs the hub refuses (ADR-3374) after the task got a notice of the head was told only with the next
-- hourly repeat. The guard (`agent_hub.openpulls.store`, "Refused rows") now compares the refused rows of the head with
-- those its earlier orders had, and orders at once for one that none of them had.
--
-- `hub.core_pull_order.refused`: a mark for each refused row with its reason, a part of their SHA-256 in lower-case hex
-- (`agent_hub.automerge.ignores.marks`), only on `notice` and `start`; null without a refused row and on every existing
-- row. No name of a row and no personal data; the facts of the head keep at most 100 rows.
--
-- The hub does not delete (E-66): no row changes; the history triggers copy the whole row (`hub.keep_row()`), so they
-- need no change. The previous hub code names its columns in its INSERT and UPDATE, so it runs unchanged and leaves the
-- column null; a head it told is told once more.

ALTER TABLE hub.core_pull_order
  ADD COLUMN refused text[]
  CONSTRAINT core_pull_order_refused CHECK (
    refused IS NULL
    OR (
      kind IN ('notice', 'start')
      AND cardinality(refused) BETWEEN 1 AND 100
      AND array_to_string(refused, ',') ~ '^[0-9a-f]{32}(,[0-9a-f]{32})*$'
    )
  );
