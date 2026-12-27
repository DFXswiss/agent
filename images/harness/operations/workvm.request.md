<!-- when: to obtain a work VM explicitly, for a script or for a subagent of its own -->
- `workvm.request` – obtain a work VM explicitly, which has exactly 1 core: with `scope` `session` one of a subagent's
  own, with `command` one for the script it is for.
  Otherwise `workvm_exec` obtains one by itself:
  `{"type": "workvm.request", "params": {"scope": "session"}}`
