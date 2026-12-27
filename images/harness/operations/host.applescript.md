<!-- when: to run an AppleScript on the task owner's laptop -->
- `host.applescript` – run one AppleScript on the task owner's laptop through its laptop bridge, under the rules
  of the entry of `host.exec`
  (`script`, `timeout_seconds` up to 600; the result of `host.exec`); never the keychain or a hardware key, which the
  bridge refuses:
  `{"type": "host.applescript", "params": {"script": "tell application \"Finder\" to get name of front window"}}`
