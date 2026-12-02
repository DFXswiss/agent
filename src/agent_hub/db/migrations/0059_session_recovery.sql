-- 0059_session_recovery: the platform starts a session again that failed for a reason of its own, and a watchdog
-- ends a session that stays too long in a transitional state (HOT-51, ADR-371; 02-data-model.md section 2.4).
--
-- `session.recovery_of` names, for a main session the hub created as its automatic next attempt after a failure the
-- platform is responsible for (`agent_hub.sessions.recovery`), the failed session it continues; `recovery_cause` the
-- failure reason of that session (a session failure reason, e.g. `agent_start_failed`, `guest_unreachable`,
-- `stalled`) and `recovery_attempt` the number of this attempt in the row of automatic attempts since the last session
-- a person caused (1, 2, ...). No foreign key, like `failover_of`: both rows go with their task.
-- `session.placed_at` is the hub time the scheduler placed the session on a device; the watchdog measures a placed
-- `requested` session from it (`agent_hub.failover.watchdog`). Sessions placed before this migration have none (the
-- watchdog then takes their creation time). No column carries content.

ALTER TABLE hub.session ADD COLUMN recovery_of uuid NULL;
ALTER TABLE hub.session ADD COLUMN recovery_cause text NULL;
ALTER TABLE hub.session ADD COLUMN recovery_attempt smallint NULL;
ALTER TABLE hub.session ADD COLUMN placed_at timestamptz NULL;
