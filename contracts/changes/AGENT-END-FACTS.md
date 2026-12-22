# AGENT-END-FACTS – contract changes

ADR-027 section 3 (additive: every message that was valid stays valid).
On 2026-12-22 three main sessions failed `agent_exited` while their tasks were at work, and nothing recorded why (task 01a29fc0).
A failure of an agent that ended by itself now carries how it ended, so the next case explains itself.

## Guest journal

Producer: the guest; consumer: the runner (`src/agent_guest/contract_changes/AGENT-END-FACTS.json`).

- `guest/journal/record.json` `session.state` with `state` `failed`: the new optional `details` of an agent that ended by itself (`agent_guest.sessions.SessionManager._end_details`).
- `exit_status` is the status the command of the session's pane ended with; -1 means the pane vanished without one.
- `run_seconds` is the length of this run of the agent.
- `main_exit`, `unit_result` and `runtime_limit` are only what systemd (PID 1) wrote about the session's unit: how its main process ended (`killed 15/TERM`), the unit's result (`timeout`) and that `RuntimeMaxSec` ended it.
- No output of the agent is recorded: its pane holds the conversation.
- An older runner ignores the field.
  Fixtures: `fixtures/guest/journal/session.state/{valid/failed-details,invalid/failed-details-output}`.

## Events

Producer: the runner; consumer: the task's readers.

- `events/objects.json` `session.status` keeps its form: the runner puts the checked `details` of the guest's record into the existing flat `details` of the failure's event (`agent_runner.sessions.journal.end_details`).
