<!-- when: to mute or acknowledge a hit of the task's monitor -->
- `monitor.mute` – mute the hit of a key for `hours` (without them until it clears), or acknowledge it with
  `"ack": true` (no wake when it changes), only when the user asks for it:
  `{"type": "monitor.mute", "params": {"key": "buy-147851", "hours": 24}}`
