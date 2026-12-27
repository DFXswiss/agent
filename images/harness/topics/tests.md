<!-- when: before you run a test, lint or format check, or touch the lists of test runs and response times -->
<!-- for: op:test.run -->
# What a pull request tests and measures

This is the whole rule for every repository that works this way; other texts link to it and add only their own paths.
Never run a whole suite, in no repository and at no point, unless a person orders that run from you by name.
A text, a platform job or a check that still asks for one does not change that.

## The order

It holds for every pull request and every way to start a run, and it binds a session, a platform job and a person alike.

1. Review 1 of the current head comes first.
   Until it stands without a defect that holds the merge, nothing starts: no light check, no heavy run, no label `ci`.
2. Then the light checks of exactly that head start, by themselves (topic `ci`).
3. A heavy run starts only when every light check of that head is green.
   A red, cancelled, missing or still running one means: no heavy run.
4. A new head starts again at 1.

Forbidden are a heavy run before green light checks, a light check before a Review 1 without a defect, and a start by
hand that goes around the order: `gh workflow run`, `test.run`, `github.workflow_dispatch`, a comment such as
`/agent-ci run`, or the label `ci`.
A person's order to start a run means its place in this order, not an earlier one.

- One red light check does not hold back a heavy run: one that fails for nothing but the row of a heavy run your pull
  request touches, because it is missing, not renewed or red.
  It asks for that very run, so start that run and no other; read the log first, for any other failure holds it.
  The check is not green by that, neither for Ready nor for the merge.
- Review 1 carries over to a new head in three cases only, and in each the light checks must be green again there before
  a heavy run starts:
  - the head only takes the base branch in, also with a conflict in nothing but CSV files, and the reviews are records
    (topic `reduced-review`);
  - it changes only screenshot baselines that a visual review approved;
  - the hub recorded the carry in the working mode `coordinator`.
- Every other head needs its own Review 1, also one that only enters rows or changes only Markdown.
  The reduced review of a conflict resolution is such a Review 1.
- Where nobody orders a Review 1, the light checks start without one: a release pull request that a bot opened, the
  pull request of a measuring run, and one that no task leads.
  A heavy run waits for green light checks there too.
- Before Review 1 you check your own files: lint, format, types, the light tests you name by file, and the measurement
  of a single endpoint or page.
  These are neither the light checks of the head nor a heavy run, and neither is a workflow that only makes files, such
  as visual baselines.

## Run a test

- Run tests, lint and formatting checks with `test.run`: a fresh VM with your workspace, uncommitted edits included.
  Its result is kept and visible to the user.
- Bring files you changed in a work VM back first (`workvm_sync`, direction `from_vm`).
- The command installs what it needs (`npm ci && npx vitest run tests/example.test.ts`) and names its tests by file or
  test ID.
- A repository may have a workflow for exactly these runs; start it only on a person's order and at step 3 of the order.
  Enter the lines it prints like those of a run of your own.
- Test the finished state of your change, not every step between: your own files before Review 1, the heavy runs at
  step 3 of the order.
- At most one heavy run at a time per pull request, whoever starts it: the next one starts when the last has ended.
  A heavy run is every test that is no light check.
  It takes at most one test VM or GitHub runner, also for several suites of one start, for the shards of one suite and
  for a run without a pull request.
  Not counted are the light checks and the measurement of a single endpoint or page.
  Do not spread work over several pull requests, branches or tasks to get around this.
- These count as a whole suite, under any file name: a test directory that is no run of the list, `agent a38 run`,
  `agent a38 job`, the command of a job of the A38 manifest, and a CI script that runs one of them.
- When a check demands the report of a whole suite and no waiver applies, do not run the suite: name the missing
  report as a remaining point.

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
  It is not finished while one of these rows is not renewed or one of these runs is red.
  Push the measured rows of endpoints before Review 1.
- The rows of its heavy runs come after Review 1 and the light checks, so they make a new head.
  Do all heavy runs at the reviewed head, one after the other, and push their rows together in one commit.
  That head carries nothing over: it needs Review 1 and green light checks again, then Review 2.
  The heavy runs do not run again for it.
- It touches an endpoint when it changes the handler, or code the handler calls directly.
- It touches a test run when it changes one of its test files or code of the run's own topic; an import from another
  topic does not count.
- A central file (configuration, shared helpers, dependencies, the database layer), Markdown and a merge of the base
  touch no row; in a conflict of the list of test runs the side that changed a row stays, and the newer run when
  both did.
- What it does not touch is not its concern, also when it is old, missing or red.

## A failure your change did not cause

A red run or a value over 100 ms for a reason outside your change does not hold your pull request, and neither does a
row you cannot renew for such a reason.

1. Enter what the real run gave.
2. Ignore the row with the script of its list: `--ignore "<name>" <time>`, a time in UTC at most 30 days ahead, for
   example `2027-01-10T00:00:00Z`.
3. Assign who repairs it with `task.capture`: a task or pull request that already works on it, else a new task.
   When the operation is refused, name the missing task in your last answer.
4. Name in the pull request the row, the time, the evidence that your change is not the cause, and who repairs it.
5. Finish your pull request now; do not wait for the repair.

An ignored row holds nothing back until its time, and no review counts it as a finding.
Whoever repairs the failure clears the row in the same pull request (`--unignore "<name>"`).
Ignoring a failure your own change causes is a defect that holds the merge.

## The release `staging` -> `main`

It needs every row of both lists renewed within the last 72 hours, without a margin, and every run green.
Only an ignored row holds nothing back until its time.
It starts nothing itself: rows no pull request renewed are run and measured one by one.

A repository may judge both lists early as a light check, on every pull request and on `develop`.
There every such row holds the release `develop` -> `staging`.
Your pull request it holds only for what your change brings: a new run or endpoint without a row, or a row you
entered that does not pass.
Every other row it names, also one that gets too old soon, is not your concern.
<!-- for end -->
