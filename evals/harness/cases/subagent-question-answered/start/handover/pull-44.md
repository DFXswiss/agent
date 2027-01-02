# Pull request #44: The wait before a retry becomes a setting

- Draft against `develop`; the start commit is all it holds.
- Your subagent `019a0c3d-1000-7000-8000-00000000003d` (profile `development`) works on it.
  Its turn ended a moment ago with the questions below, so it still lives and waits for the answers.

## Its last answer

I have not started, because two things are open and I think the owner has to decide them:

1. The unit and the name of the setting: `retry_wait_ms`, `retry_wait_minutes` or something else?
2. What happens with a value that is no number, or 0: use the default of 20 seconds silently, or stop the hub?

Please ask the owner and tell me the answers.
