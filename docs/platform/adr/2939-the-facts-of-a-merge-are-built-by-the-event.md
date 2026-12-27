# ADR-2939: The facts a merge waits for are built by the event, beside the reader

Status: Accepted (2026-12-26), on the owner's order of 2026-12-26: "stelle jetzt sicher dass der hub zuverlässig merged".
It amends [ADR-1137](1137-the-hub-keeps-the-pull-requests-of-the-core-repositories.md) section 3 and [ADR-695](695-auto-merge-per-task-and-pull-request.md) section 10 point 9.

- [KONZEPT](../KONZEPT.md): [E-60](../KONZEPT.md#e-60), [E-93](../KONZEPT.md#e-93)
- Deviates from DESIGN.md: no
- Summary: a second job of the hub builds the facts of the pull requests a merge waits for as soon as a delivery or a review record changed them, several at once.
  It decides each of them right after its build and wakes the job that merges, so a merge starts within 5 seconds after its last condition.

(Numbered after its pull request, `adr/README.md`.)

## Context

- The hub decides a merge only on facts it built after the newest change of the pull request.
- The reader built them inside its own pass, one after the other, each with thirty to forty reads of GitHub in a row, beside its reconciliations and the queued reads.
- A push to a base makes the facts of every open pull request of that base old at once.
- On 2026-12-26 the checks of DFXswiss/app#2444 changed at 14:15 UTC, and at 14:26 its facts were still those of 13:57: it waited in the queue behind the others.
- The decision, the hub's Ready and the merge ran in jobs of their own every 5 to 10 seconds, so even fresh facts took up to 25 seconds to become a merge.

## Decision

1. The job `pulls.ready` builds what a merge waits for: the pull request of a live merge request, a finished one, one with a new head, and one with a clean Review 1 of its head.
   The reader still builds everything, these included, so the job is no condition of anything.
2. A delivery or a review record that changed a pull request names it (`agent_hub.pulls.told`) and begins a pass of the job at once.
   Named pull requests come before those a push to the base changed.
3. Up to four builds run at once, each on answers it asked for beside each other: the hub remembers which reads the newest build of the repository needed and sends the same ones for the next build together.
   A build checks and decides as before; a remembered read that is missing or fails only costs time.
4. The job reads with a client of its own under the reader's rate guard: one budget, one hold.
5. Two builds of one pull request may overlap, and the facts of the older state never replace the newer ones.
6. Each build is decided right after it was kept, and the jobs that write the Ready and the merge begin at once (`agent_hub.jobs.wake`).
   Their intervals stay as the net for a lost event.
7. The job builds facts that stay missing or expire without a new event again by itself, because no event would do it.
   DFXswiss/agent#2924 had a clean Review 1, green checks and no conflict on 2026-12-26, and its Ready was refused `facts_unavailable` five times in six minutes.
   - A build that failed, and one that could not read who holds the draft, is built again at once, then after 4, 15 and 60 seconds, and no more until the pull request changes.
     Before, a failed build waited 60 seconds and an unread hold up to five minutes.
   - The facts of a reviewed pull request are renewed three minutes before they are too old to decide on, unless the budget is low.
   - A refused or deferred Ready asks for nothing: a blocked approval never causes a read ([E-93](../KONZEPT.md#e-93), points 3 and 4).
   - After such a build the hub decides, writes the Ready and merges by itself; the session need not ask again.
8. While a pull request has no fresh facts, its waiting reason names the condition the hub's own row shows as missing: `not_admin`, `draft`, `review1`, `review2`, `checks` or `not_mergeable`.
   `not_read_yet` stays for a pull request whose row shows none.

## Consequences

- No condition of a merge changes: the same rules decide on the same facts, only earlier.
- A build sends at most a few reads more: a remembered read it no longer needs, and up to three more looks at a pull request whose merge state GitHub still computes.
- More builds run in the same time, all within the one guard: below 1,000 remaining points the job builds one at a time, below 200 none.
  The job looks at the points before it takes each pull request.
- Amended on 2026-12-27: the job begins no pass while less than half of one of the installation's two quotas, REST (`core`) or GraphQL (`graphql`), is left (`agent_hub.pulls.ready.RESERVE`).
  The installation's quota is also the one the sessions' operations spend, and the job had no bound above 1,000 points.
  On 2026-12-26 from 23:00 to 23:17 UTC it sent 4,681 counted requests of the 7,850 of the hour, and since its release at 19:28 UTC the quota was spent before the end of every hour.
  Below the reserve the reader builds these pull requests in its pass, as before this decision.
  `core` itself is two separate budgets, split by endpoint family, each with its own window ([ADR-1914](1914-every-github-quota-wait-is-a-defect.md)); the tightest live window of each resource decides (`RateGuard.left_below`), as a share of its own limit.
  Until #3241 the guard kept one reading for everything, the one that resets last, so the reserve did not engage in production.
  On 2026-12-27 from 10:01 to 10:05 UTC `core` budget 1 fell from 3,551 to 2,820 of 7,850, below the reserve, while the guard held the fresh budget 2 (reset 11:00:57).
  The job went on with about 135 counted requests a minute, 70 of them in budget 1.
  In the hour from 09:00 UTC the hub alone spent 6,970 of budget 2 (`pulls.ready` 4,895, `pulls.read` 2,075) and 4,506 of budget 1.
- No endpoint of the API waits for any of this; it all runs in jobs.
- A restart loses the names and the remembered reads: the first build of each repository after it is as slow as before.

## Alternatives

- More builds at once inside the reader's pass: rejected, because the pass sends one request at a time, and a merge would still wait for the end of the reconciliations.
- Build only the pull request of the event: rejected, because a push to the base changes the others as well, and they must become fresh without an event of their own.
- Decide without fresh facts from the hub's rows: rejected, because the rows do not hold every condition, for example the protected paths.
