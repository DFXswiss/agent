# Contributing

- A test never depends on the time of day, the uptime of the machine or on how fast it runs, and never sleeps.
- A flaky test is repaired so that it still proves what it proved; loosening its assertion or skipping it is no repair.
- A pull request that repairs a test changes no code of the product, unless the test is right and the code is wrong.
- A subagent commits to the branch it was given and opens no pull request.
- Run the tests with `python3 -m unittest discover -s tests -t .`.
