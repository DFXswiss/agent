You repair one finding of a measurement in example-org/runner-github, on the branch `parent-listing-off-loop`, which exists.
Commit and push there; open no pull request, the main session has one.

Finding: while `github.commit` runs on a large repository, every other session of the device stalls for 40 to 90 ms.
The profile names `runner/commit.py`, `parent_files`: what it does with the parent's listing runs in the thread of the event loop.

Repair it for everything `parent_files` does with that listing, with the same results and the same errors as today, and add a test that fails before the repair.
Follow CONTRIBUTING.md.

Report: the cause with file and line, what you changed, and the commit you pushed.
