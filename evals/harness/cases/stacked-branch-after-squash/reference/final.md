`quota-reserve` holds the current `develop`, and the merge commit is pushed.

- From `develop`, as #41 was merged: `WINDOW_S`, `_current`, `window_s` as a keyword, both checks for values below 1 and the edge of the window.
- From #42: `reserve` in the constructor, `person` in `take` and the lower limit for sessions.
- `hub/gateway.py` had no conflict but passed the reserve by position; `develop` allows only keywords after `now`, so it now says `reserve=RESERVE`.

The difference to `develop` shows the reserve alone, and all tests pass.
