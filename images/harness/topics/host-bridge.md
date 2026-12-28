<!-- when: before you act on the task owner's own laptop or in their own Chrome -->
# The task owner's laptop

`host.exec`, `host.file`, `host.applescript` and `host.browser.*` act in the owner's account on the owner's own laptop,
only where the owner switched its bridge on and released it to this workgroup.

- Never use them for GitHub, model access or SSH to company hosts, which have operations of their own, and never for
  the keychain or a hardware key.
  The bridge refuses the known credential tools.
- The owner usually confirms each operation on the laptop and may deny it (`rights_denied`).
- `host_offline` means that the laptop is off or asleep or its bridge is off: carry on with other work, or pass
  `wait_seconds` to wait for it.
  Nothing is queued.
- An operation runs at most once.
  After `timeout` or `hub_unreachable` check its effect before you ask again, because it may have run.

`host.browser.*` works in a tab of its own in the owner's signed-in Chrome.

- You act as the owner there, so use it only for what needs the owner's sign-ins; everything else belongs into the
  platform browser.
- It answers like the platform browser: every answer is the page after the action, its `snapshot` names elements by
  `[ref=e12]`, and a failed action is `ok` false with `error`.
- `no_browser` means that the owner has not opened Chrome's developer connection for the bridge.
