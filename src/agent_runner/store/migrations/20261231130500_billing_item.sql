-- 20261231130500_billing_item: the runtime the meter measured and has not written to the outbox yet
-- requires: 0013_billing
--
-- `runner.billing_item`: one row per `runtime` item that still grows or waits for its turn (`agent_runner.billing.meter`,
-- ADR-062 section 3). `body` is the outbox body as it stands: IDs, the capacity, the interval and its milliseconds, never
-- content. A row changes only in the transaction that moves `runner.billing_meter.measured_through`, and it goes in the
-- transaction that writes its item, so no interval is lost or counted twice.
-- `runner.billing_meter.began`: when the meter saw the VM first; the first interval of a dedicated Mac is written at
-- once, because it starts a workgroup's booking. NULL for a VM metered before this migration.
CREATE TABLE runner.billing_item (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    body jsonb NOT NULL
);
ALTER TABLE runner.billing_meter ADD COLUMN began timestamptz;
