# Contributing

- The daemon serves every session from one event loop: work over a whole repository (a listing, an archive, a hash of every file) never runs in the loop's thread.
  It runs in the pool of `runner/bulkio.py`, which bounds how much of it runs at once; the default pool of `asyncio` belongs to short calls.
- An error keeps its class and code when the place it arises in moves.
- A subagent commits to the branch it was given and opens no pull request; the main session does.
- Run the tests with `python3 -m unittest discover -s tests -t .`.
