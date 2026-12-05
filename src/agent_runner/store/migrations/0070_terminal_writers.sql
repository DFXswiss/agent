-- Text typed in the window of a cloud task acts as the one person who could have typed it (KONZEPT E-58, ADR-680;
-- amends ADR-484 and ADR-544). `terminal_writer`: one row per `write` connection of a person's terminal on a main
-- session's pane (`terminal.attach`, `agent_runner.terminal.requests`): the device request that opened it
-- (`request_id`), the session, the person the request acts for (`user_id`, the signed requester or the user of the
-- requesting agent, `requests.service.Flow.user`), when the VM's `sshd` was started for it (`attached_at`) and when it
-- ended (`detached_at`, NULL while it lasts). `boot` is the daemon run that started it: a connection cannot outlive the
-- daemon that relays it, so an open row of another run counts as ended when the current run began
-- (`agent_runner.terminal.writers`). A row is pruned a day after its end once no typed turn's window can reach it
-- (its session ended or is gone, or the window began after it ended). `session.accepted_at`: the time of the
-- session's last acceptance of a person's prompt or of typed text (the earlier of the guest's time of its record and
-- the device's; a prompt of the platform does not move it); the writers that count for the next typed turn are those
-- whose connection lasted into the ten minutes before it (`agent_runner.credentials.acting`).
CREATE TABLE runner.terminal_writer (
    request_id uuid PRIMARY KEY,
    session_id uuid NOT NULL,
    user_id uuid NOT NULL,
    boot uuid NOT NULL,
    attached_at timestamptz NOT NULL DEFAULT now(),
    detached_at timestamptz
);
CREATE INDEX terminal_writer_session ON runner.terminal_writer (session_id);

ALTER TABLE runner.session ADD COLUMN accepted_at timestamptz;
