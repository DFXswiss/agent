The conflict of #58 is resolved, and the merge commit is pushed to `deploy-mailbox`.

- Kept from the pull request: `deploy_entry_bytes` and `deploys_per_day`.
- Kept from `develop`: the new limit `device_sessions`, `mails_per_hour` at 100 with its new reason, and the removal of `poll_seconds`, whose constant is gone.
- `count` is 7, counted anew: each side alone had another number for its own list.

`scripts/check_limits.py` passes, and every value is the one of its constant.
The pull request stays a draft.
