-- A turn of text typed into a main session's pane (KONZEPT E-72, ADR-636): `session.turn_typed` is true while the
-- session's last accepted turn holds text typed into the pane, no prompt the runner delivered and no continuation of
-- the platform (`agent_runner.credentials.acting.prompt_accepted`); it stays after `idle` until the next accepted
-- prompt, so a continuation of the turn reads it (`acting.continue_turn`). Such a turn acts as the agent of
-- its task like any other; only the switch of a working mode needs the verified text of a person's instruction, which
-- a typed turn does not have (typed text is stored nowhere, E-46), so `task.mode` refuses it (`modes.quote`).
ALTER TABLE runner.session
    ADD COLUMN turn_typed boolean NOT NULL DEFAULT false;
