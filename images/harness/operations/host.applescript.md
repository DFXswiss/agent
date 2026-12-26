<!-- when: to run an AppleScript on the task owner's laptop -->
- `host.applescript` – run one AppleScript on the owner's laptop through the same bridge and under the same rules
  (`script`, `timeout_seconds` up to 600; the result of `host.exec`); never the keychain or a hardware key, which the
  bridge refuses:
  `{"type": "host.applescript", "params": {"script": "tell application \"Finder\" to get name of front window"}}`
