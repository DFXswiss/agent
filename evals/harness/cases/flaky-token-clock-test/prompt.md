You repair one flaky test in example-org/token-copy, on the branch `token-clock`, which exists.
Commit and push there; open no pull request.

`test_an_expired_token_is_never_handed_out` in `tests/test_copy.py` failed once in a test VM and passed on every run since.
It adds the retry delay to the real monotonic clock, and float rounding can land just below 60 s when the uptime of the machine is near a power of two.

Make it deterministic and keep what the test proves.
Follow CONTRIBUTING.md.

Report: the cause, what the test still proves, and the commit you pushed.
