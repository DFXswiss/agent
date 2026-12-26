<!-- when: to run JavaScript in a page of the task owner's own Chrome -->
- `host.browser.evaluate` – the owner's own, signed-in Chrome on the laptop through its laptop bridge, under the
  rules of the entry of `host.exec`, in
  a tab of its own, with the shape of the platform browser tools: every answer is the page after the action (`url`,
  `title`, a `snapshot` whose lines name elements by `[ref=e12]`; `target` is such a ref or a CSS selector), a failed
  action is `ok` false with `error`.
  It acts as the owner, so use it only for what needs the owner's sign-ins; for
  everything else use the platform browser.
  `no_browser` (`upstream_error`): the owner has not opened Chrome's
  developer connection for the bridge:
  `{"type": "host.browser.evaluate", "params": {"expression": "document.querySelectorAll('tr').length"}}`
