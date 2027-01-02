<!-- when: before you start a check or a heavy test run of a pull request, or push after its Review 1 -->
# The order of the runs

This is the whole rule; every other text links to it.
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
What a person starts or merges on the pull request's page through their own GitHub account is their own act: it holds
for that act alone and is no order to you to leave this order.

- The whole way is: Review 1, light checks fully green, heavy runs, their rows, the check of the rows.
  No light check asks for the row of a heavy run, so there is no exception to "fully green".
  Where a repository has a check of the rows, such as `heavy test rows` in `DFXswiss/agent`, it is no light check.
  It appears at a head only once every due heavy run has its row there: green when each passed or is ignored, else red.
  While a run has no row, there is no such status: that is no green, so do not wait for it, and the hub holds Ready and
  the merge as while nobody has judged the rows.
  A branch whose workflow file is older than that check takes the base branch in first: its light checks still ask for
  the rows and cannot turn green before the heavy runs.
- Review 1 carries over to a new head in four cases only, and in each the light checks must be green again there before
  a heavy run starts:
  - the reviews are records and the head only takes the base branch in, also with a conflict in nothing but Markdown and
    CSV files (topic `reduced-review`);
  - the reviews are records and its new commits change nothing but CSV files, such as the rows of a run;
  - it changes only screenshot baselines that a visual review approved;
  - the hub recorded the carry in the working mode `coordinator`.
- Every other head needs its own Review 1, also one with a commit that changes only Markdown.
  The reduced review of a conflict resolution is such a Review 1.
- The rows of the heavy runs make a new head that needs the light checks again; the reviews are carried.
  Do all heavy runs at the reviewed head, one after the other, and push their rows together in one commit that changes
  nothing else.
  Order no new Review 1 for it; the heavy runs do not run again for it, and a Review 2 not given yet follows there.
- Where nobody orders a Review 1, the light checks start without one: a release pull request that a bot opened, the
  pull request of a measuring run, and one that no task leads.
  So they do for a pull request of DFXswiss/agent that changes nothing but result rows of test runs: it gets no review.
  A heavy run waits for green light checks there too.
- Before Review 1 you check your own files: lint, format, types, the light tests you name by file, and the measurement
  of a single endpoint or page.
  These are neither the light checks of the head nor a heavy run, and neither is a workflow that only makes files, such
  as goldens.
- The script that makes the visual baselines runs only when your change alters what the images show or one of them is
  missing, after a Review 1 without a defect and green light checks, for the specs concerned alone, and as a
  `test.run`.
  A baseline that is not committed yet is no defect of that Review 1, and a light check that is red only because of it
  does not hold the script.
  Where missing images are the whole change, no file stands for a review yet: there the script runs first.
  The new images are more than CSV, so their head needs a new Review 1, unless a visual review approves them.

## Heavy runs

- A heavy run is every test that is no light check: a run of the list of test runs, a workflow that starts such runs and
  a heavy suite.
  It runs outside the CI: no check of a pull request or of a branch is a heavy run (topic `ci`).
  Not counted are the light checks and the measurement of a single endpoint or page.
- At most one heavy run at a time per pull request, whoever starts it: the next one starts when the last has ended.
  It takes at most one test VM or GitHub runner, also for several suites of one start, for the shards of one suite and
  for a run without a pull request.
  Do not spread work over several pull requests, branches or tasks to get around this.
