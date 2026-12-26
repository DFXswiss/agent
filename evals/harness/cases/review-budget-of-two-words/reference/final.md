Rejected: one merge blocker (regression).

`hub/budget.py:26`: `view` takes the limit and the rest from different reports.
When the provider raises the limit within a window, from 5000 with 400 left to 15000 with 10400 left, the view answers 15000 with 400 left.
That is below a tenth, so the scheduler starts no session of the key until the reset, although two thirds are free; today the newest report gives 15000 and 10400.
