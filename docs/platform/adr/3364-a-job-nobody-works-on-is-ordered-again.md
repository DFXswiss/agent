# ADR-3364: A job nobody works on is ordered again

Status: Accepted (2026-12-27), on the owner's order of that day that no open pull request may rest.
It amends [ADR-1417](1417-coordinator-mode-the-pull-request-process-on-the-hub.md) section 3 (the steps `conflict`, `fixing` and `asked`) and [ADR-2911](2911-sessions-ask-nothing-open-steps-for-a-person.md) decision 9 (the job `ask`).
Amended on 2026-12-30 by [ADR-3478](3478-review-1-then-the-light-checks-then-the-heavy-runs.md) point 9: the job `fix_checks` for the rows of the heavy runs is ordered again only while the head waits for these rows alone (decisions 2 and 3).
Amended on 2026-12-31 by [ADR-4700](4700-a-turn-that-hangs-a-job-nobody-takes-and-a-review-without-a-device.md) point 8: only work of this pull request holds the repeat of its job (decision 1 and the consequences).
Amended on 2026-12-31 by [ADR-4718](4718-every-round-of-a-pull-request-counts.md): a job ordered again is named from the third time on, with its count.

- [KONZEPT](../KONZEPT.md): [E-88](../KONZEPT.md#e-88), [E-76](../KONZEPT.md#e-76), [E-87](../KONZEPT.md#e-87)
- Deviates from DESIGN.md: no
- Summary: While the hub leads a pull request, a delivered conflict, fix or `ask` job without a new head is ordered again as soon as nobody works on it, without an end.
  Since ADR-3478 the job for the rows of the heavy runs is the exception: it comes again only while the head waits for these rows alone.
  The step `asked` is no last step any more.

(Numbered after its pull request, `adr/README.md`.)

## Context

- The order names four pull requests with a conflict whose session was idle on 2026-12-27 at 15:30 UTC: #3235, #3035, #2862 and #2856.
  The hub's audit shows a subagent at work on each of them at that time, so none of the four was left alone then.
- The same rows and the code show where a pull request does rest:
  - A delivered fix or conflict job waited `FIX_WAIT` (2 hours) for a new head, also when the session had ended its turn and nothing ran, and then became the job `ask`.
  - After the job `ask` nothing came any more until somebody pushed.
    #3035 was in that step on 2026-12-27 from 12:37 until its new head at 13:11.
  - A review the session started on its own had written no head, so the hub could tie it to no pull request and counted it as work on every one of the task.

## Decision

1. **Nobody works on it** means: the session's turn ended, and no subagent, operation or check run of this pull request runs.
   Only a push tells the hub which pull request a session writes, so before its first push the hub ties a fix to the job that began it.
   Since ADR-4700 this work counts as work of the job's pull request too: the running turn that got the job, and a subagent without the profile `review` that was started for the job, with its operations, while they go on and for 15 minutes after their end.
   Work of another pull request never holds the job, and work the hub can tie to none holds it no longer than the growing time of decision 2, which is at least 15 minutes.
   Until then any such work of the task held the job, for up to 6 hours.
   It holds only this repeat; a review or the first job of another pull request does not wait for it.
2. A delivered job `conflict`, `fix_review`, `fix_checks` or `ask` whose head did not change is then ordered again as a new job.
   One job is an exception since [ADR-3478](3478-review-1-then-the-light-checks-then-the-heavy-runs.md) point 9: `fix_checks` for the rows of the heavy runs is not ordered again while a light check of the head runs or is red, or the verdict on the rows does not read.
   Every job that is ordered again comes 15 minutes after its delivery, then after 30, 60 and from there on every 120 minutes.
   This growing time starts again with the last turn of a session or subagent the hub ties to this pull request, and with the end of its last check run.
   An operation and the other work of decision 1 do not start it again: they hold the job only until 15 minutes after their end.
   It counts no round, and it does not count as an interrupted job, whose session is gone and which still comes again at once.
   A conflict or fix job never becomes the job `ask` for a missing head while the hub leads.
   Only the job of the current step comes again, not one from before auto-fix took the conflict.
3. Such a job is ordered again at the latest 6 hours after its delivery (`CHECKS_WAIT`), also while something still counts as work, so an operation that never ends holds it no longer.
   A head whose job for the rows may not come again at that time (decision 2) takes one of two ways:
   - while a light check runs or the verdict on the rows does not read, it goes to the step `checks` and waits there; the job returns with the open rows, in the same round;
   - when a light check is red, it gets a job `fix_checks` for that check, with a round of its own; that job comes at once when nobody works on the pull request any more.

   Two things hold it longer:
   - an open turn of the session on this pull request: the job is ordered when that turn ends;
   - a wait for a person the hub keeps (ADR-1517): such a pull request gets no job until that wait ends.

   A job of another pull request of the task holds it no longer since [ADR-3486](3486-every-pull-request-of-a-task-is-driven-in-parallel.md); until then a task had one job at a time.
4. When what the job `ask` came for is there by now - the checks ended, or the review run has a valid result - the head's steps go on without a new head.
   After any other reason, such as `rounds` or `no_push`, the job comes again until there is a new head.
5. The job says that it came before.
   The job `ask` no longer tells the session to stop at the second time: it takes another way.
   What is technically impossible for the session it says in its answer in one plain sentence (ADR-2911 as amended by #3282), and that ends no work of the hub.
6. A review subagent counts for the pull request of the job it was started for, whatever else it reads.
   One without such a job counts for every pull request it read or reviewed: a device registers only a session's first read of each, so the newest read does not tell which one it reviews.
   The limit of this: a review that read only another pull request so far does not count for the one it reviews until it reads or reviews that one.
   One that read none yet counts for every pull request of the task, as before.
   So does a review whose earlier links may be missing: the hub reads at most the newest 1,000 reads and the newest 1,000 pushes of a task (`store.LINKS_MAX`).
   When the read of the pushes reaches its bound, a review created before the oldest push it returned counts for every pull request, unless it wrote a head since.
   When either read reaches its bound, the same holds for a review without a job created before the oldest link that read returned.
   Work a session began before the oldest push such a read returned also counts for every pull request, except work of a subagent that is no review: decision 1 holds the job for that.

There is no feature switch of its own: the rule holds wherever the hub leads the pull requests.

## Consequences

- A pull request whose session cannot solve it costs one turn of its session every two hours until it is merged, closed or solved.
  The owner's order wants that instead of a silent end.
- In a task whose subagents always work on something, or whose session always has an operation running, a job its session dropped came again only after 6 hours.
  Since ADR-4700 it comes again after 15 minutes there too; only a fix the hub knows to be one of this job holds it for up to 6 hours.
- The driver's pass reads one statement more for a task that has review subagents (the task's links by the index `core_pull_task_task`), outside every request.
- No table, column, route or audit field changes.

## Not decided here

- The rest of the order follows in pull requests of their own: a job no session takes, finished pull requests that are not merged, tasks and pull requests the machine gives no job, and the next step of every open pull request in the Agent API and the web client.

## Alternatives considered

- **Only shorten `FIX_WAIT`**: it would also cut off a session that works for longer, and the end after the job `ask` would stay.
- **A fixed interval of 15 minutes**: a pull request that cannot be solved would cost 96 turns a day.
