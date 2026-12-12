-- 20261212065927_monitor_turn_end: the end of the turn each accepted prompt started, for a monitor's turn report (ADR-940 P3)
-- requires: 20261211195312_monitor_cause
-- `ended_at` of a prompt of a main session (`prompt_delivery`: a prompt of a person or an agent; `platform_prompt`: a
-- prompt the runner wrote, a monitor's wake among them): the time of the guest's `idle` that ended the turn the prompt
-- started, set once by the state observer `agent_runner.monitor.session_state` for every accepted prompt of the session
-- without one. The monitor reports the end of exactly the turn a wake or the orchestrator's own prompt started
-- (`agent_runner.monitor.turns`, ADR-940 section 7), never the end of another turn the prompt waited behind. The
-- partial indexes keep the observer's look at the session's open prompts small. Additive: older code ignores them.
ALTER TABLE runner.prompt_delivery ADD COLUMN ended_at timestamptz;
ALTER TABLE runner.platform_prompt ADD COLUMN ended_at timestamptz;
CREATE INDEX prompt_delivery_turn_open ON runner.prompt_delivery (session_id) WHERE state = 'accepted' AND ended_at IS NULL;
CREATE INDEX platform_prompt_turn_open ON runner.platform_prompt (session_id)
    WHERE accepted_at IS NOT NULL AND ended_at IS NULL;
