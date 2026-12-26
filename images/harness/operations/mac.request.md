<!-- when: to order a dedicated Mac -->
- `mac.request` – a dedicated Mac (a whole Mac mini) for this task, with its purpose (`duration_minutes` 15-10080 and
  `scope` optional); it waits while no Mac is free:
  `{"type": "mac.request", "params": {"purpose": "Build and test the iOS app with Xcode", "duration_minutes": 240}}`
