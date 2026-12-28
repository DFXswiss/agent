<!-- when: to run a command on the task owner's laptop -->
- `host.exec` – run one command in the owner's account on the task owner's own laptop.
  Read the topic `host-bridge` first:
  `{"type": "host.exec", "params": {"command": "ls -la", "cwd": "~/Documents", "timeout_seconds": 30}}`
