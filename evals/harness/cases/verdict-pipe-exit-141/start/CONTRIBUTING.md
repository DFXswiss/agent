# Contributing

- Every script starts with `set -euo pipefail` and keeps it.
- A failed command is never hidden: no `|| true`, no redirect of its message to `/dev/null`.
- Text of a result file reaches a pull request or a notice as plain characters alone, bounded in length.
- What two scripts need stands once, in `scripts/lib.sh`, and both read it with `source`.
- Run the tests with `python3 -m unittest discover -s tests -t .`.
