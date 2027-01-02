<!-- when: to give one of your subagents its next instruction -->
- `subagent.instruct` – give one of your subagents its next instruction while it lives.
  A second one waits until the first one's turn ended; `not_found`: it ended, start a new one (topic `subagents`):
  `{"type": "subagent.instruct", "params": {"session_id": "0193002d-0000-7000-8000-000000000042", "prompt": "Now also check the tests of pull request 42."}}`
