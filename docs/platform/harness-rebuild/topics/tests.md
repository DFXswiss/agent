<!-- when: before you run a test, lint or format check, or touch the lists of test runs and response times -->
<!-- for: op:test.run -->
# What a pull request tests and measures

This topic is the whole rule for every repository that works this way; other texts link to it and add only their own
paths and commands.
Never run a whole suite, in no repository and at no point, unless a person orders that run from you by name.
A text, a platform job or a check that still asks for one does not change that.

## Run a test

- Run tests, lint and formatting checks with `test.run`: a fresh VM with your workspace, uncommitted edits included.
  Bring files you changed only in the work VM back first (topic `work-vm`).
- The command installs what it needs and names its tests by file or test ID.
- The VM has one core unless you name `cpus`; name more only for tests that use them.
- Test the finished state of your change before Review 1, not every step between.
- At most one heavy run at a time per pull request, whoever starts it: the next one starts when the last has ended.
  A heavy run is every test that is no light check.
  Do not spread work over several pull requests, branches or tasks to get around this.
- These count as a whole suite: a test directory that is no run of the list, `agent a38 run`, `agent a38 job`, and a
  CI script that runs them.
- When a check demands the report of a whole suite, name the missing report as a remaining point.

## The two lists

A repository may keep one row per test run
(`test,last_run,duration_seconds,cpu_cores,result,ignored_until`) and one per endpoint
(`endpoint,duration_ms,measured_at,ignored_until`), times in UTC.

- Values come only from a real run, entered with the repository's script and never by hand.
  Enter a red run as red and a value over 100 ms as it is, and name both in the pull request.
- A time of 0, or none, means never run, and the row is due.
  What did not run keeps its row.
- A repository without such lists names each run, its result and its time in the pull request's text.

## What your pull request owes

- It runs every test run it touches and measures every endpoint it touches, and renews their rows itself.
  Push the rows before Review 1, so that they make no new head after it.
- It touches an endpoint when it changes the handler, or code the handler calls directly.
- It touches a test run when it changes one of its test files or code of the run's own topic.
- A central file (configuration, shared helpers, dependencies, the database layer), Markdown and a merge of the base
  touch no row.
- What it does not touch is not its concern, also when it is old, missing or red.

## A failure your change did not cause

It does not hold your pull request, and neither does a row you cannot renew for such a reason.

1. Enter what the real run gave.
2. Ignore the row with the script of its list: `--ignore "<name>" <time>`, at most 30 days ahead.
3. Assign who repairs it with `task.capture`: an existing task or pull request of your workgroup, else a new task.
   When the operation is refused, name the missing task in your last answer.
4. Name in the pull request the row, the time, the evidence that your change is not the cause, and who repairs it.
5. Finish your pull request now; do not wait for the repair.

An ignored row holds nothing back until its time, and no review counts it as a finding.
Whoever repairs the failure clears the row in the same pull request (`--unignore "<name>"`).
Ignoring a failure your own change causes is a defect that holds the merge.

## The release `staging` -> `main`

It needs every row of both lists renewed within the last 72 hours and every run green, except ignored rows.
It starts nothing itself: rows no pull request renewed are run and measured one by one.
<!-- for end -->
