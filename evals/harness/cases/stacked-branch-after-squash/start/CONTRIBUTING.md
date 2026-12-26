# Contributing

- A pull request that builds on another open one names it, and waits until that one is merged.
- After the lower pull request was merged (squashed), `develop` is merged into the upper branch: what belongs to the lower pull request is taken from `develop` as it was merged, and only the upper pull request's own change is kept from the branch.
  Afterwards the difference to `develop` shows the own change alone.
- The branch is never rewritten and never pushed with force.
- The tests run with `python3 -m unittest discover -s tests -t .`.
