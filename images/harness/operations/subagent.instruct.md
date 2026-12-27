<!-- when: to give one of your subagents its next instruction -->
- `subagent.instruct` – give one of your subagents its next instruction; it keeps its conversation and works on one
  instruction per turn, so a second one waits until the first one's turn ended.
  The result names the
  `instruction_id`:
  `{"type": "subagent.instruct", "params": {"session_id": "0193002d-0000-7000-8000-000000000042", "prompt": "Now also check the tests of pull request 42."}}`
