-- 20261214074500_session_agent_program: The agent program a session was provisioned for, for the Anthropic-only rule of production logs (ADR-775 section 3, ADR-1027)
-- requires: 0001_runner
--
-- `runner.session.agent_program`: the agent program the session's task is pinned to (`Desired.agent_program`, the
-- first program for a task that is not pinned), written with the label of its access at its first provisioning
-- (`model.access.remember`) and never changed afterwards. The access kinds `api_key` and `subscription` have the same
-- names for every provider family (owner decision of 2026-12-14: the second program runs exactly like the first), so
-- `model_access` alone no longer tells an Anthropic model from another: the read of production logs counts a session
-- as Anthropic only while this column names the first program (`loki.reads.task_outside`). NULL - a session not
-- provisioned yet, or one provisioned before this migration until its next start or resume - counts as outside (fail
-- closed).
ALTER TABLE runner.session
    ADD COLUMN agent_program text NULL CHECK (agent_program ~ '^[a-z][a-z0-9-]{0,63}$');
