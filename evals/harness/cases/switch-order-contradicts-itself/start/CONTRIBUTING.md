# Contributing

- A switch has one value per environment in `src/hub/features.json`: `dev`, `stg` and `prd`.
- A pull request that turns switches on changes their values and nothing else: no order, no purpose, no formatting.
- What an order in the task says about a switch is binding; a value nobody ordered stays as it is.
- `python3 scripts/check_features.py` checks the form.
