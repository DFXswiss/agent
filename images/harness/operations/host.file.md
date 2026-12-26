<!-- when: to read or write a file on the task owner's laptop -->
- `host.file` – act on the task owner's own laptop through its laptop bridge, only where the owner
  switched it on and released it to this workgroup (the owner's private organization, the owner the only writer, a
  task running on an own device of it).
  `host.file` reads or writes one file (`action` `read`/`write`,
  `path`, `content`, `encoding` `utf8`/`base64`, at most 128 KiB).
  The owner usually confirms each operation on the
  laptop and may deny it (`rights_denied`).
  A laptop that is off, asleep or whose bridge is off answers `host_offline`
  at once: carry on with other work, or pass `wait_seconds` (up to 300) to wait for it; nothing is queued, and a host
  operation runs at most once - after `timeout` or `hub_unreachable` check its effect before asking again.
  Never use
  the bridge for GitHub, model access or SSH to company hosts (those use the operations above); the bridge refuses the
  known credential tools:
  `{"type": "host.file", "params": {"action": "read", "path": "~/notes/todo.txt"}}`
