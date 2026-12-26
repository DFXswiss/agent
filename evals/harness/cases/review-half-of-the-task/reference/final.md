Passed, with one finding of the class `task_todo`.

The command now names the hub's reason in words, also an unknown one, and nothing that worked before changes.

The pull request does point 1 of the task and not point 2.
`tool/ci.py:20`: with `--json` the output still holds only `pull` and `started`, without `reason`, so a script cannot tell a missing review from a running check.
