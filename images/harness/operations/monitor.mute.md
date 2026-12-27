<!-- when: to mute or acknowledge a hit of the task's monitor -->
- `monitor.mute` – mute the hit of a key for `hours` (without: until it clears), or acknowledge it with `"ack":
  true` (no wake for a change), when the user asks for it:
  `{"type": "monitor.mute", "params": {"key": "buy-147851", "hours": 24}}`
