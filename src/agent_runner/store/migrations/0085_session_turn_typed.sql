-- A turn of text typed into a main session's pane (KONZEPT E-71, ADR-636): `session.turn_typed` is true while the
-- session's current turn (since its last `idle`) holds text typed into the pane, no prompt the runner delivered and no
-- continuation of the platform (`agent_runner.credentials.acting.prompt_accepted`). Such a turn acts as the agent of
-- its task like any other; only the switch of a working mode needs the verified text of a person's instruction, which
-- a typed turn does not have (typed text is stored nowhere, E-46), so `task.mode` refuses it (`modes.quote`).
ALTER TABLE runner.session
    ADD COLUMN turn_typed boolean NOT NULL DEFAULT false;
