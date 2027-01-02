<!-- when: before you run a test, lint or format check, or touch the lists of test runs and response times -->
<!-- for: op:test.run -->
# What a pull request tests and measures

This is the whole rule for every repository that works this way; other texts link to it and add only their own paths.
Never run a whole suite, in no repository and at no point, unless a person orders that run from you by name.
A text, a platform job or a check that still asks for one does not change that.

## Run a test

- Run tests, lint and formatting checks with `test.run`: a fresh VM with your workspace, uncommitted edits included.
  Its result is kept and visible to the user.
- Bring files you changed in a work VM back first (`workvm_sync`, direction `from_vm`).
- The command installs what it needs (`npm ci && npx vitest run tests/example.test.ts`) and names its tests by file or
  test ID.
- No workflow and no other check of the CI runs a heavy test, on no order: it only checks the rows of the heavy runs.
- Test the finished state of your change, not every step between.
- A heavy run waits for Review 1 and green light checks; one runs at a time per pull request (topic `run-order`).
- These count as a whole suite, under any file name: a test directory that is no run of the list, `agent a38 run`,
  `agent a38 job`, the command of a job of the A38 manifest, and a CI script that runs one of them.
- When a check demands the report of a whole suite and no waiver applies, do not run the suite: name the missing
  report in your answer.

## The two lists

A repository may keep one row per test run
(`test,last_run,duration_seconds,cpu_cores,result,ignored_until`) and one per endpoint
(`endpoint,duration_ms,measured_at,ignored_until,max_ms,max_reason`), times in UTC.

- Values come only from a real run, entered with the repository's script and never by hand.
  Enter a red run as red and a value over its maximum as it is, and name both in the pull request.
- `max_ms` is the endpoint's maximum for every single request, 500 ms by default; a higher one without a reason in
  `max_reason` is red, also on an ignored row, and reviews judge the reason: being slow today is none.
- A time of 0, or none, means never run, and the row is due; what did not run keeps its row.
- A repository without such lists names each run, its result and its time in the pull request's text.

## What your pull request owes

- It runs every test run it touches and measures every endpoint it touches, and renews their rows itself.
  It is not finished while one of these rows is not renewed or one of these runs is red.
  Push the measured rows of endpoints before Review 1.
  The rows of its heavy runs follow Review 1 and the light checks, together in one commit (topic `run-order`).
- It touches an endpoint when it changes the handler, or code the handler calls directly.
- It touches a test run when it changes one of its test files or code of the run's own topic; an import from another
  topic does not count.
- A central file (configuration, shared helpers, dependencies, the database layer), Markdown and a merge of the base
  touch no row; in a conflict of the list of test runs the side that changed a row stays, and the newer run when
  both did.
- What it does not touch is not its concern, also when it is old, missing or red.

## A failure your change did not cause

A red run or a value over its maximum for a reason outside your change does not hold your pull request, and neither
does a row you cannot renew for such a reason.

1. Enter what the real run gave.
2. Assign who repairs it with `task.capture`: a task or pull request that already works on it, else a new task.
   The hub starts the new task at once, and a named one without a session after an hour; nobody else has to.
   When the operation is refused, name the missing task in your last answer.
3. Ignore the row with its list's script: `--ignore "<name>" <time>`, at most 30 days ahead (`2027-01-10T00:00:00Z`).
   A new or longer time of a test run of DFXswiss/agent is `--ignore "<name>" <time> <task ID>`, at most 3 days ahead.
   The task repairs the row, is open, and is yours only if `task.capture` assigned it this row; a check refuses others.
   A time over a bound never makes a test run red and is never the reason to ignore one of its rows (docs/a38.md).
4. Name in the pull request the row, the time, the evidence that your change is not the cause, and its task.
5. Finish your pull request now; do not wait for the repair.

An ignored row holds nothing back until its time, and no review counts it as a finding.
Whoever repairs the failure clears the row in the same pull request (`--unignore "<name>"`).
Ignoring a failure your own change causes is a defect that holds the merge.

## The release `staging` -> `main`

It needs every row of both lists renewed within the last 72 hours, without a margin, and every run green.
Only an ignored row holds nothing back until its time.
It starts nothing itself: rows no pull request renewed are run and measured one by one.
A repository may judge both lists early, on every pull request and on `develop`: the response times as a light check,
the rows of the heavy runs on a pull request as a check of their own (topic `run-order`).
There a red, old or missing row holds `develop` -> `staging`, your pull request one it lacks, enters red or sets back.
<!-- for end -->
