# Contributing

- Every bug fix brings a test that fails before the fix.
- A failure is logged with its traceback and the key of what failed, never swallowed.
- The module docstring states the rules of the module; a change of a rule changes it.
- Run the tests with `python3 -m unittest discover -s tests -t .`.
