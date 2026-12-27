<!-- when: to run an AppleScript on the task owner's laptop -->
- `host.applescript` – run one AppleScript on the task owner's laptop; the answer is that of `host.exec`.
  Read the topic `host-bridge` first:
  `{"type": "host.applescript", "params": {"script": "tell application \"Finder\" to get name of front window"}}`
