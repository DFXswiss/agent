-- 20261214074500_session_agent_program: The agent program a session was provisioned for, for the Anthropic-only rule of production logs (ADR-775 section 3, ADR-1027)
-- requires: 0001_runner
--
-- `runner.session.agent_program`: the agent program the session's task is pinned to (`Desired.agent_program`, the
-- first program for a task that is not pinned), written with the label of its access at its first provisioning and
-- at every renewal that follows an order (`model.access.remember`, `model.gateways.taken`) and never changed once
-- set. The access kinds `api_key` and `subscription` have the same names for every provider family (owner decision of
-- 2026-12-14: the second program runs exactly like the first), so `model_access` alone no longer tells an Anthropic
-- model from another: the read of production logs counts a session as Anthropic only while this column names the
-- first program (`loki.reads.task_outside`).
--
-- Backfill: every session this device provisioned before this migration (`model_access` set) ran the first program -
-- no device offered the second program before this release (its attack-suite gate, `images/atk-gate.json`, is not
-- passed) - so those rows get `claude-code`, and a session of the first program that already read production logs
-- keeps reading them after the update. A session without an access yet keeps NULL and gets its program when it is
-- provisioned; a row written later without a program counts as outside (fail closed).
ALTER TABLE runner.session
    ADD COLUMN agent_program text NULL CHECK (agent_program ~ '^[a-z][a-z0-9-]{0,63}$');

UPDATE runner.session SET agent_program = 'claude-code' WHERE model_access IS NOT NULL;
