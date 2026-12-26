# Contributing

- One blank line stands between two rows of a list, so changes of neighbouring rows merge without a conflict.
- A test compares what the check says as a whole, its exit code and its lines, never a part that another fault leaves unchanged.
- A pull request that only adds tests changes no script; a fault a test finds is reported, not repaired there.
- Run the tests with `python3 -m unittest discover -s tests -t .`.
