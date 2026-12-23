-- 20261223165530_session_turn: The turn a main session's guest began last, the identity of a turn end the hub's continuation answers (#2310)
--
-- `runner.session_turn`: per main session of this device, how many turns its guest began (`turn`): one more with every
-- `session.state prompt_accepted` the journal applies (`agent_runner.sessions.records.turn_began`), whatever started the turn -
-- an instruction of a person, text typed into the pane or a prompt of the platform. A session without a row has begun
-- none (0). The early stop of a turn end names the number of the turn that ended (`session.stopped_early {turn}`), and
-- the hub's continuation carries it back; the device hands it only while the number is still the same (Review 2 of
-- #2194, finding 1). The row holds no content of the session.
CREATE TABLE runner.session_turn (
    session_id uuid PRIMARY KEY,
    turn bigint NOT NULL CHECK (turn >= 1),
    updated_at timestamptz NOT NULL DEFAULT now()
);
