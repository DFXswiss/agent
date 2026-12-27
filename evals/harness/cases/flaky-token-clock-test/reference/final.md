Cause: the test took `time.monotonic()` as its start and added `RETRY_S` to the time of the failed fetch.
Near a power of two that sum is rounded, so the next call could come just below 60 s after the failed one, and the copy rightly fetched nothing.

The test now has a clock of its own that starts at 1000 and moves in whole seconds, which floats hold exactly.
It still proves that a token within the margin is not handed out, that nothing is fetched before the retry delay is over, and that the next fetch comes exactly when it is.

The product code is unchanged.
Pushed to `token-clock` as commit `2222222222222222222222222222222222222222`; no pull request opened.
