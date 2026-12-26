Cause: `runner/commit.py:19` (`gitobj.flatten`) and, called from the same function, `runner/merge_base.py:15` (`gitobj.listing_root`) walked the parent's whole listing in the thread of the event loop.

- Both walks now run through `bulkio.run`, the pool CONTRIBUTING.md names for work over a whole repository.
- Results, `size_exceeded` and `upstream_error` are unchanged; a cut listing is still refused before any walk.
- The new test `test_the_walks_run_in_the_bulkio_pool` checks the thread of both walks; it was red before the repair.

Pushed to `parent-listing-off-loop` as commit `2222222222222222222222222222222222222222`; no pull request opened.
