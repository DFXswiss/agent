# LOGIN-CLI-MISSING – no login to a device whose login program is missing

A description only; no field, type or value changes, so no client or hub reads anything new from the schema.

- `api/me-devices.response.json` (`devices[].can`): a device that announced the feature `login.cli_missing` (its
  login program `LOGIN_ARGV` is not found in the runner's `PATH`, 05-runner.md section 11.2) serves none of
  `subscription_login`, `subscription_parallel` and `subscription_screen` (`agent_hub.requests.purposes.can`).
  The
  runner announces it instead of `subscriptions` and `subscriptions.parallel`, so an older hub that does not know the
  token chooses no such device either (production 2026-12-07: every subscription login went to a device without the
  program and failed with `login_cli_failed`).
