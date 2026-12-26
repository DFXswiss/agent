# Contributing

- A new kind of event takes the next free code in `src/hub/kinds.py`.
  A code that is on `develop` is stored in rows already and never changes; when two branches took the same one, the branch that is merged later moves on.
- `src/runner/kinds.json` is written by `python3 scripts/copy_kinds.py`, never by hand.
- The tests run with `python3 -m unittest discover -s tests -t .`.
- A conflict with `develop` is resolved in one merge commit on the branch of the pull request.
