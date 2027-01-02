-- 20270102070000_github_delivery_installation: the newest relayed delivery about an installation, kept with the relay's position (KONZEPT E-105, follow-up of #5698)
-- requires: 20261221213000_github_delivery_raw
--
-- A delivery about an installation has the hub ask GitHub again. That ask was known only to the process that relayed the
-- delivery: when it stopped first, or was the old one of a rollout, the next process asked by the timer alone.
-- `installation_seq` moves in the statement that moves the position, and every pass of a relay reads it with the
-- position, so each process sees a delivery it was not told of.
--
-- Additive: 0 until the next such delivery. A hub of before leaves it as it is.

ALTER TABLE hub.github_delivery_relay ADD COLUMN installation_seq bigint NOT NULL DEFAULT 0;
