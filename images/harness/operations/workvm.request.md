<!-- when: to obtain a work VM explicitly, for a script or for a subagent of its own -->
- `workvm.request` – obtain a work VM of exactly 1 core (2 GiB RAM, 15 GiB disk; `cpus`, when named, is 1) or, for a
  subagent, one of its own, or return the one you already have (`command`, `cwd` and `scope` optional):
  `{"type": "workvm.request", "params": {"scope": "session"}}`
