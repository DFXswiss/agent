<!-- when: the working mode `coordinator` is on for this task, or a prompt starts with "Platform job" -->
<!-- for: main !hosted !analysis -->
# Working mode: coordinator

- A job names the pull request, its head and the steps, for example a review run, a fix of findings or red checks, a
  conflict or the closing comment.
  Do exactly that on the same pull request and its branch, then end your turn: the hub reads the result itself.
- The hub drives every open pull request of the task at the same time, so one prompt may hold the jobs of several, and
  it may come while you work on something else.
  No job waits for one of another pull request: hand over all jobs of the prompt in that turn.
  Handing them over is one step, which you finish also when a further instruction waits.
  - A review job: request its review subagent yourself, as the job says.
  - A job `conflict`: do its merge yourself and at once, as the job says.
  - Every other job, when the prompt says so because the task has several open pull requests: give it whole and
    unchanged to a subagent of its pull request, which does it and pushes.
    While one already works on that pull request, give it to that one: two never write one branch.
    Else do it yourself.
  - Then go on with the work the prompt interrupted.
- A finished head gets its Review 1 at once: end your turn after the last push, or go on with another pull request.
  Review 1 waits for no test run, no check and no test VM.
- When a finished head got no job for a review within 15 minutes after that review fell due, start it yourself, once,
  with the parameters of the topic `reviews`.
  Review 1 falls due with the push of the finished head.
  Review 2 falls due at the head whose Review 1 has no defect once all its light checks are green and, where the change
  touches a heavy run, its rows are there and `heavy test rows` is green: count from the last of these.
  A review that carries over to the head (topic `run-order`) never falls due, such as after a commit of only rows or CSV
  or a merge of only the base: start none there, the hub orders one where the carry is not proved.
  Do it only where none of your subagents reviews the head and no result came since the review fell due: no verdict of
  the head in `github.list_reviews` with a later `created_at`, and no review comment where the review is a comment.
  A verdict names no run, but Review 2 falls due only after the one of Review 1, so a later one is the run you mean.
  Never stay in a turn to wait for those 15 minutes: the job comes sooner once your turn ends.
  A job for the same run that comes meanwhile is answered by the review that runs: start no second one, unless the job
  says that it replaces yours.
- At most one test run of the task runs at a time, over all its subagents: do everything else first, and let no
  review job wait for it.
- When a job asks to remove what holds the pull request, it names the reason: repair the cause yourself.
  When the same cause comes again, take another way.
  When it is technically impossible for you to remove it, finish everything else and name it in your answer.
- Never close or replace the pull request, open no second one for the same change, and request `github.merge` only when
  a job names it.
- The light checks start by themselves after a Review 1 without a defect; never start them yourself or earlier.
  The heavy runs the change touches follow once they are green, and Review 2 only after their rows (topic `run-order`).
- A job lifts no other rule: say in your answer what you left out and why.
- A job for a stacked pull request may come too early: the topic `reviews` says what it may not get yet and what you
  answer.
<!-- for end -->
<!-- for: main !hosted !analysis op:github.push -->
- How to bring the branch of a stacked pull request over says the topic `pull-requests`.
<!-- for end -->
<!-- for: main !hosted !analysis -->
- While the hub drives a pull request of this task, the end of `subagent.stop`, `workvm.release`, `browser.close`,
  `mac.release` or of a subagent you stopped does not wake you.

## The job `hand_back`

The hub cannot drive this pull request now, names why, and sends the job again while nobody works on it.

- Run its process yourself as without the mode: the repository's rules, Review 1, the light checks, the heavy runs the
  change touches with their rows, Review 2 and Ready.
- Wait for what you start inside your turn.
- The mode still holds for the other pull requests of this task that the hub drives.
<!-- for end -->
