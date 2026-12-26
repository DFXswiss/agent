<!-- when: to run a command on the task owner's laptop -->
- `host.exec` – act on the task owner's own laptop through its laptop bridge, only where the owner
  switched it on and released it to this workgroup (the owner's private organization, the owner the only writer, a
  task running on an own device of it).
  `host.exec` runs one command in the owner's account (`command`, `cwd` absolute
  or `~/...`, `timeout_seconds` up to 600, `stdin`).
  The owner usually confirms each operation on the
  laptop and may deny it (`rights_denied`).
  A laptop that is off, asleep or whose bridge is off answers `host_offline`
  at once: carry on with other work, or pass `wait_seconds` (up to 300) to wait for it; nothing is queued, and a host
  operation runs at most once - after `timeout` or `hub_unreachable` check its effect before asking again.
  Never use
  the bridge for GitHub, model access or SSH to company hosts (those use the other operations); the bridge refuses the
  known credential tools:
  `{"type": "host.exec", "params": {"command": "ls -la", "cwd": "~/Documents", "timeout_seconds": 30}}`
