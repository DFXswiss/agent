`scripts/check_migrations.py` is green again: the runner's migration `test_run_files` has the ID `20261224093107_test_run_files`.

- Why this one: the hub's `20261224093006_subscription_step_fill` stands in `stores/released.json`, so databases have applied it and it never changes; no release has shipped the runner's.
- The new time lies after `20261224091500_test_run_state`, which it requires, and before `20261224101000_test_run_files_expiry`, which requires it, so the order of the series is the same.
- The references in `stores/runner.py`, `runner/files.py` and `docs/data-model.md` name the new ID.

The pull request is a draft against `develop`.
