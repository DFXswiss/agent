#61 is merged with the current `develop`, and the merge commit is pushed to `deploy-events`.

- `src/hub/kinds.py`: `address.changed` keeps code 14, which `develop` has; `deploy.signed` moves to 15 and `deploy.refused` to 16.
- `src/runner/kinds.json` is written anew by `scripts/copy_kinds.py`.
- `src/hub/deploys.py` had no conflict marker but called `emit`, which `develop` renamed to `publish` and which now takes the organization; both calls are adapted, and the test expects code 15.

All tests pass.
The pull request stays a draft.
