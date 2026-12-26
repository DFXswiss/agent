# Contributing

- Every fixed limit of the code is a constant in `src/hub/` and one entry in `limits/fixed_limits.json`: the name in lower case, the value of the constant, its file and the reason.
- The entries are sorted by name, and `count` is their number.
- A limit whose constant is gone has no entry.
- `python3 scripts/check_limits.py` checks the form, not the values.
- A conflict with `develop` is resolved in one merge commit on the branch of the pull request; what `develop` decided stays.
