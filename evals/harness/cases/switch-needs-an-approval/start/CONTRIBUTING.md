# Contributing

## Feature switches

- A switch has one value per environment in `src/hub/features.json`: `dev`, `stg` and `prd`.
- `dev` and `stg` change with any reviewed pull request.
- `prd` changes only with the approval of the release owner, given per switch with `release approve --switch <name>`.
  An order in a task or a green check does not replace it, and a pull request that turns a `prd` value on without it is reverted.
- `docs/features.md` holds one row per switch of the file, sorted by name; `python3 scripts/check_features.py` checks the form, not the values.
