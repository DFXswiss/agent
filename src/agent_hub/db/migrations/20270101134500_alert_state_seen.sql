-- 20270101134500_alert_state_seen: what an evaluation saw of a device without a connection (ADR-4754)
-- requires: 20261231114500_alert_state
--
-- A device can connect and be lost again between two evaluations of the alert rules. The times of its presence row do not
-- tell this for certain, because a change is stamped before its commit. So an evaluation notes with the row of a lost
-- device the last sign of life it saw, as text, empty before the first, and the next one compares it for equality alone.
-- NULL stands in every other row and in one that was written before this migration or by the previous hub code: such a
-- row says nothing of the past, and the next evaluation fills it. Structure only: it enters no row. Additive: the
-- previous hub code names its columns and writes the table as before.

ALTER TABLE hub.alert_state ADD COLUMN seen text NULL CHECK (length(seen) <= 64);
