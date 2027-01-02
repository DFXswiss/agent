# ADR-1939: The hub decides and writes Ready

Status: Accepted (2026-12-21), work package WP-29b (item RG-01) of [ADR-1932](1932-the-minimum-runner-version-rises-for-vm-operation-only.md).
Moves the Ready rule of [ADR-1298](1298-no-ready-before-review-1-and-review-2.md) from the runner to the hub; builds on [ADR-538](538-a-runner-is-only-hardware.md), [ADR-820](820-a-device-decides-nothing.md), [ADR-1660](1660-merge-requests-merge-grants-and-one-merge-executor.md) and [ADR-1661](1661-the-hub-orchestrates-pull-request-events-and-the-employee-write-path.md).
Amended on 2026-12-27 by [ADR-2930](2930-a-review-stays-valid-when-the-head-only-takes-develop-in.md): a review record the hub carried over to a head is that head's own Review 1 or Review 2 here.
Amended on 2026-12-28 by [ADR-3726](3726-what-a-person-may-do-on-github-works-on-the-platform.md): a person's own Ready in the browser is written by the central executor with the person's GitHub account, and a missing review is a condition the person names.
The hub's rule and its writer stay as they are for every session and for auto-merge.

- [KONZEPT](../KONZEPT.md): [E-78](../KONZEPT.md#e-78), [E-76](../KONZEPT.md#e-76), [E-80](../KONZEPT.md#e-80)
- Deviates from DESIGN.md: no
- Summary: When a pull request may leave draft is decided by the hub from its own facts, and the hub's own writer marks it ready; a runner only names the target in plaintext and writes no Ready.
  The check is gated on the runner feature `ready.hub`, so the hub and the runners may be released in any order: an older runner of version 7 or later, which still decides Ready with its own rule and takes the hub's Review 2 model in it, registers as before and is never refused; the hub's minimum runner version does not change (`MINIMUM` 6).
  Since #2104 (ADR-1932, amendment of 2026-12-22 point 3) a runner below `policy.GATE_WORK_MINIMUM` (7) or of an unknown version gets no gate work: its `github.update_pull_request` is refused `runner_outdated` and auto-merge hands it no `ready` order; its VM work goes on.
  The runner's own version rises by one (ADR-1932 section 1: it carries out something an older runner does not) with
  the raise file `runner_raises/ADR-1939.json` of the ADR-1299 amendment of 2026-12-22: one raise file after the frozen
  raises 2 to 11, with no number of its own (section 5); in develop's merge order it is the sixth raise file, version 17.

(Numbered after its pull request, `adr/README.md`.)

## Context

The owner's rule of 2026-12-21: „sowas hat nichts auf einem runner software verloren, runner sind lim vm runner, sie lassen eine lim vm laufen“.
The runner decided Ready in `agent_runner.github.ready_rule` (`check`, `need_of`, `hold_of`): a person's draft hold as ADR-1905 reads it, Review 1 and a clean Review 2 of exactly the head, the Review 2 model of the base.
It ran in the pre-check and the executor of `github.update_pull_request` and in `automerge.ready`, which carried out the hub's auto-merge order `ready` with the merge account.
A change of that rule needed a runner release (ADR-1882, ADR-1932 item RG-01).
The hub keeps almost every fact the rule needs: its reader's facts of each head (`hub.core_pull_facts`, `prflow.facts.FactsAssessor`), the Review 2 model it decided (`automerge.rules.policy.decide`), a person's draft hold, the links of each task (`hub.pr_link`, `hub.core_pull_task`),
and the pull request lifecycle writer of the coordinator role per organization (`prflow.live.GitHubWriter` through `prflow.live.OrgWriters`, ADR-1759 section 7: `pull.lifecycle`).
The merge executor sends nothing but the approved merge with its protected `merge` token and, before it, the merge of the base into the checked head with `pull.base` (E-93, [ADR-1660](1660-merge-requests-merge-grants-and-one-merge-executor.md) section 4), and writes no Ready.
Its draft hold (`draft_hold`) is auto-merge's: a first-run review comment newer than a person's hold releases it.
ADR-1905 reads a person's hold for Ready more strictly - only a person's Ready ends it -, so this change adds that reading to the kept facts (`hubfacts.READY_HOLD`, from the same timeline, no further read).
ADR-1905 section 1 also leaves the draft events of the account the operation acts as out of the hold, so a session takes its own pull request out of draft again.
The runner knows that account and names it as a fact of `ready_target` (`actor`: the token's user ID and login, `ready_target.actor_of`); the kept fact keeps the reading with every person's event (`state`), the account of the event that decided it (`holder`) and the reading without that account's events (`else`), and the hub reads it for the request's account (`draft_hold.hold_for`).
A bot's or an app's event, the platform's App included, holds nothing; a person's Ready ends the hold.
ADR-1905 withdrew the refusal where the trusted `.github/pr-guard.json` gives Ready to the A38 guard (`guard_owns_ready`): who asks is no condition, and the hub keeps no fact of it.

## Decision

### 1. The runner names the target, the hub decides at the registration (check H3e)

A runner of this change announces the feature `ready.hub` (`agent_hub.device.features.READY_HUB`).
For every `github.update_pull_request` that passed its local checks it names `ready_target` in its registration
(`agent_runner.github.ready_target`), only to a hub with `limits.api` 9: `wanted` false, or - for `draft` false on a
pull request that is a draft at GitHub - `wanted` true with the repository, the number, the head its pre-check read
the pull request's link tag (as `merge_target` of #1905 names it) and, as a fact, the GitHub account the operation
acts as (`actor`, user ID and login, where the runner knows it).
The hub decides in the registration's transaction (`agent_hub.operations.readying.decide`, a few indexed statements, no GitHub call, ADR-1191):
the runner's plaintext repository and number name a pull request the session's task works on by the hub's own records
(`readying.OWN`, as H3d of ADR-1905 reads it: a row of `hub.core_pull_task` of the task by its title or in a working
role, under whatever key epoch its links were tagged, so a key rotation refuses no pull request linked before; the tag
decides nothing), in a repository whose pull requests the hub's reader keeps (`not_coordinated` when the repository is
no listed, coordinated one of the organization, else `not_own`), the pull request is open (`not_open`) at exactly that head
(`stale_head`) and a draft in the reader's row as the runner read it (`facts_unavailable`), the hub has fresh facts of
exactly that head and base (`facts_unavailable`; a trusted guard file that does not read built no facts), no person's
draft hold as ADR-1905 reads it (`hubfacts.READY_HOLD` read for the request's `actor`, exactly `none`: a person's
`convert_to_draft` newer than a person's Ready is `draft_hold`, a review comment never ends it, the events of the
account the operation acts as and of a bot or an app hold nothing; a timeline
that did not read, or kept facts built before the fact, `facts_unavailable`), the approval policy loaded when the facts were built, so the Review 2 model of the base was
decided (`review_unreadable` otherwise, as develop's rule; kept fact `hubfacts.REVIEW2_MODEL_READ`), Review 1 clean
(`review1_missing`), Review 2 clean with the decided model (`review2_defects`, `review2_missing`), and the hub's
writer can write for the organization now (`hub_writer_unavailable`).
A refusal is `rejected` with `rights_denied` and answers its reason (`ready_target: {refused}`); the session reads `ready_rule=<reason>`.
Merge conditions (light checks, the text, protected paths) never decide Ready.
Who asks is no condition (ADR-1905): `lifecycle.auto_ready` of the trusted guard file refuses nothing.
An accepted answer always comes with a recorded intent.

### 2. The hub writes Ready outside the request path

An accepted Ready records one `ready` intent of the new mode `hub` in `hub.core_pull_intent` (migration `20261221230823_core_pull_intent_hub`), keyed by the pull request, the head and the operation, and answers `ready_target: {accepted: true}`; the device's executor then writes nothing.
The job `prflow.ready` (`agent_hub.prflow.ready`, every 10 seconds) carries each such intent out at most once, like
`prflow.live` (its claim and its run rows in `hub.core_pull_intent_run`): pending intents are read in pages with a
cursor of `recorded_at` and `id`, so intents deferred for want of facts never starve newer ones; under the advisory
lock of the key it revalidates the pull request (open, at the intent's head, still a draft) and asks the hub's facts
again by the same rule (a hold that did not read yet waits), claims it, writes outside every transaction with the
organization's writer of the coordinator role (`prflow.live.OrgWriters.writer_of`, the `prflow.live.GitHubWriter`
that `prflow.live` already writes `pull.lifecycle` with: `ready`, GraphQL `markPullRequestReadyForReview`), and
records `done`, `refused:<code>` or `failed`.
The pull request's node ID is the central reader's (`hub.core_pull.node_id`, migration
`20261221230824_core_pull_node_id`, read with every read of the pull request) and is handed to the writer with the
write, so the writer reads no GitHub before it (E-93); while one is missing the intent stays unclaimed for the next
pass.
The writer is asked only for an intent the hub would claim now: the read-only revalidation (the reader's row, the hub's facts, the writer for the organization) runs first, so an intent deferred for want of facts or of the writer costs no token.
Never the merge executor's writer: its protected `merge` token sends nothing but the approved merge (E-93), and it has
no Ready method.
Where no writer of the coordinator role is registered for the organization (`prflow.live.WRITER`), Ready fails closed and visibly: the registration refuses `hub_writer_unavailable` before an intent is recorded, auto-merge tells `ready_writer_unavailable` (section 3), and the job claims nothing.
Amended by #2801: the hub's start registers one (`prflow.ready_writer.register`), also while the switch `hub_pr_live` is on.

#### Compensation of a push during the write

GitHub's `markPullRequestReadyForReview` takes no expected head, so a push between the job's revalidation and its
write marks the newer, unreviewed head ready (against ADR-1298).
The Ready is therefore answered with the head GitHub marked (`prflow.live._READY` asks
`pullRequest { headRefOid isDraft mergeable mergeStateStatus }`: the write's own answer, no read of GitHub of its own, E-93), and
`prflow.live.GitHubWriter` returns it.
Amended on 2027-01-02: the same answer names the merge state, so a Ready of exactly the decided head goes on to its merge in the same pass ([ADR-3487](3487-a-finished-pull-request-is-decided-at-once.md) point 7).
A Ready GitHub carried out but whose pull request it could not answer is unclear and never refused.
When that head is another one than the intent's, the job records, in the transaction of the Ready's outcome, one
`draft_hold` intent of the mode `hub` for the answered head, keyed per Ready (`prflow.ready.compensation`, the
attempt `revert:<key of the Ready>`), so it is recorded once - for every pull request the hub readied, whether or not
a link of auto-merge watches it.
A later Ready of the same head that races again records its own compensation (Review 1 of 9514847): after a first
compensation set the first newer head back to draft and the session brought the readied head back and asked Ready
again, a push during the second write is set back to draft as well, and the fallback answers from that Ready's own
compensation.
`prflow.ready` writes it through the same `pull.lifecycle` writer (`convertPullRequestToDraft`) against the reader's
current head: any open head out of draft other than the readied one, so a second push after the race (B, then C)
leaves C no more ready than B; the new head needs its own Review 1 and Review 2.
An answer with the newer head does not say who took the pull request out of draft:
`markPullRequestReadyForReview` also succeeds on a pull request that is no draft any more and answers its head alike
(Review 1 of 53ec47b), so the pull request may have been made ready before the write - by another hub Ready of the
same head that wrote first, or by a person after a push.
So this compensation, like the one of an unclear Ready below, writes back only on positive evidence that the readied
Ready's own write made it ready (`prflow.ready._hub_wrote`, with `prflow.ready.OTHER_READY`); it waits while the
facts of exactly the current head do not read or do not name it yet (at most `store.LIVE_WINDOW`: a compensation
whose facts never arrive within it expires unwritten and the newer head stays ready, the same bound as a reader that
stays behind, a missing node ID or a missing writer), and it is `stale`
for a person, another bot or app, an event outside that Ready's own write, or another hub Ready claimed or done after
its claim.
While the reader is behind - its row still shows the readied head, or a newer head still a draft because the push's
delivery came before the Ready's - the compensation waits (`deferred`, `prflow.ready._behind`), at most
`store.LIVE_WINDOW`; it is `stale` only for a closed pull request, a draft a person or a session made, or the cases
below.
The reader records the newer head leaving draft through the hub's own Ready at its own read time, after the
compensation was recorded and as late as its reconciliation; that change - the first to false at or after the claim
of exactly the Ready that wrote, without an upper bound - is the race's own and never cancels the compensation
(`prflow.ready.DRAFT_SINCE`): any later Ready of a person or a session needs a change to true first, which counts.
The compensation names that Ready by its key (`detail.readied_key`), so another Ready of the same head - a session's
accepted while auto-merge's wrote, stale later or never run - never moves the start.
Every bound of these statements is an index condition, so also a generic plan of a prepared statement never reads a
pull request's older history.
Where a link of auto-merge watches the pull request, the task is told once (`not_ready` with the reason
`ready_reverted`, audited `pr.auto_merge`; `automerge.store._reverted`), and only once the compensation's own run is
`done`: while it has no outcome auto-merge keeps looking, and one that ended without its write (`stale`,
`refused:<code>`, `failed`) is told nothing.
The outcome of a hub Ready is recorded at the end of its write (`ran_at`), its claim at its start.

Only for an answer without the head does auto-merge's report fall back to the reader (`readying.revert`), for a link
whose state marks an older head readied.
It looks only at the head the link's state marks readied (its head key), never at another head's Ready, and of that
head at the Ready that wrote, else at one that may have written, else at one still being written, else at the newest
other (`readying.READIED_BEFORE`); a Ready only recorded, not claimed yet, keeps the look open for at most
`store.LIVE_WINDOW`.
A Ready of that head is settled once its compensation has an outcome (at that outcome's row), or, without a
compensation, once it ended - GitHub answered it with its own head, or it ended clearly without the write (at its
newest run row) - or once it was never claimed within `store.LIVE_WINDOW` (at the window's end).
Its lifetime runs from its record to its settlement.
Readies of the head whose lifetimes overlap are judged together, and only the newest such group counts
(`readying._judged`, Review 1 of 3a898eb and of 07edfac): a Ready counts as later only when it was recorded after
every Ready before it was settled - after the compensation's outcome row, or for a Ready answered with its own head
after its `done` row.
So a Ready asked again after the first one was settled (the head brought back) - recorded, in flight, `failed` or
`refused:github_5xx` - keeps the look open and is told from its own compensation, never `reverted` from the first
one's or `settled` from the first one's own head.
Within the group the look stays open while any Ready of it is not settled (it judges the first of them, ranked as
above); once all are, it answers `reverted` when any compensation of the group was written and `settled` only when
none was.
So two Readies in flight together - auto-merge's and a session's of one head, both answered with the newer head or
one of them unclear, where one compensation set the newer head back to draft and the other then ended `stale` - are
told `ready_reverted` once, never hidden as `settled`.
For a Ready the job closed (`done` or an unclear outcome) the fallback records nothing of its own: the job
records in the outcome's transaction the compensation of every answer with another head or none and of every unclear
outcome, so a closed Ready whose compensation `readying.REVERT_RECORDED` finds under neither key was answered with
exactly its own head - no race - and is `settled` (Review 1 of c8ead03).
The fallback records a compensation only for a Ready that may have written and that the job has not closed yet: a
claim older than `readying.CLAIM_WINDOW` without an outcome, before `prflow.ready._unsettled` closes it.

A Ready whose answer or outcome does not say whether it reached a newer head counts as an answer without the head:
`done` answered without the head (a 2xx whose body names none), `failed` (an error the writer did not name),
`refused:github_5xx` (a gateway status after the mutation), `refused:timeout`, `refused:unreachable` and
`refused:invalid_answer` (a sent Ready without an answer the hub could read) and a claim older than
`readying.CLAIM_WINDOW` without an outcome (the hub stopped after the write).
GitHub may have carried such a Ready out, so it is never settled for its outcome alone; clear refusals (4xx,
`graphql_error`) and `stale` are.
The job records a compensation for its own Ready answered without the head, or with an unclear outcome, in the
outcome's transaction (`detail.unclear`, keyed per Ready; the fallback finds that key as well and records none of its
own), for every pull request whether or not a link of auto-merge watches it: it waits while the reader shows the
readied head, and is `stale` when the reader saw the readied head leave draft before the newer head (the Ready wrote
there and the push came later) or a change back to draft after it (`readying.seen_ready` without the fallback's
`CLAIM_WINDOW` bound, so a lagging reader never ends it).
It writes a newer head back to draft only on positive evidence that the hub's own write made it ready: the kept fact
of exactly the current head (`hubfacts.READY_HOLD`, its `ready`, from the timeline the fact build already reads - no
read of GitHub of its own, E-93) names the coordinator role's App (`draft_hold.HUB_WRITERS`) as who took the pull
request out of draft last, within the readied Ready's own write (`prflow.ready._hub_wrote`): from its claim cut to
whole seconds - GitHub's `created_at` has no fraction - less the allowance `prflow.ready.CLOCK_SKEW_LIMIT` between
the hub's clock and GitHub's, up to its newest run row plus `readying.CLAIM_WINDOW` (`prflow.ready.RUN_TIMES`).
While the facts of the current head do not name it yet it waits (at most `store.LIVE_WINDOW`); when they name a
person, another bot or app, or an event outside that window, it is `stale`: an unclear Ready that never wrote never
undoes a person's or a session's Ready of a newer head, which the reader's change rows alone cannot tell from the
race read late.
It is `stale` as well when another hub Ready of another head of the same pull request (mode `hub`) was claimed or done
after the readied Ready's claim, from `prflow.ready.CLOCK_SKEW_LIMIT` before it on as the window starts
(`prflow.ready.OTHER_READY`): the App's event may then be that Ready's legitimate write of a reviewed newer head,
which a Ready that never wrote must not undo.
A retry of the readied head itself - auto-merge's next attempt after `readying.failed`, or H3e and auto-merge on the
same head - is no such Ready while it has not written: it readies the same head, so the race's newer head stays
unreviewed and is written back.
A retry of the readied head that ended `done` is such a Ready (Review 1 of c8ead03): it is a legitimate Ready of the
reviewed head, and the App's event and a draft change of a later push read together with it are its own, so the
compensation is `stale` and the session's later push is never set back to draft.
That holds only for a retry without a compensation of its own under either key (Review 1 of 5b8c774 and of fe143f6;
`prflow.ready.RECORDED_KEYS` probes both compensation keys of each candidate `OTHER_READY` returns on
`core_pull_intent_key`): the job records one in the outcome's transaction whenever GitHub's answer did not name exactly
the retry's own head - the clear one for an answer with another head, the unclear one for an answer without a head -,
so such a retry is not known to have written the reviewed head and is no proven legitimate Ready of it.
Two Readies of one head that both raced therefore never count against each other; and once one compensation has set
the pull request back to draft after the other Ready's write, the other compensation is `stale`
(`prflow.ready.WRITTEN_BACK`: `convertPullRequestToDraft` acts on the pull request, not on a head), so the newer head
is written back exactly once.
The job owns its claims: it holds the advisory lock of a Ready's key for the whole write (`prflow.ready._held_write`,
session-level on a connection idle outside every transaction, with the server's TCP keepalives so a backend whose
client is gone ends, and its lock with it, within `readying.CLAIM_WINDOW`; an error of the unlock is logged and never
replaces the write's result), and each pass first reads the hub Readies recorded within `store.LIVE_WINDOW` plus
`readying.CLAIM_WINDOW` (the pending page claims up to the end of `store.LIVE_WINDOW`) whose claim is older than
`readying.CLAIM_WINDOW` and has no outcome (`prflow.ready.STUCK`).
It reads that window in slices of `prflow.ready.SLICE` Readies (`prflow.ready.WINDOW`, from the partial index
`core_pull_intent_hub` alone, which includes `kind`, `org_id` and `key`) and checks one slice per statement, so no
statement grows with the Readies of the hour (ADR-1191), and only the stuck rows are fetched.
For each whose lock it takes without waiting - no process is still writing - it closes the claim `failed` and records
the same unclear compensation (`prflow.ready._unsettled`), so a hub stopped after the write is covered for every pull
request as well; a claim whose lock is held is left alone.
So ADR-1298 holds for every hub Ready, whether or not a link of auto-merge watches the pull request; only the task's
tell (`ready_reverted`) needs the link.
Its answer has three values: `reverted` (the compensation was written, `done`: told once, the mark dropped),
`settled` (nothing to compensate, or the compensation ended without its write: the mark dropped) and `open` (the
Ready still in flight, the reader's row does not show the newer head out of draft yet - its delivery of the push may
come before the one of the Ready -, or the compensation is recorded and has no outcome yet): the mark stays and the
next report looks again, at most `store.LIVE_WINDOW` after the Ready's newest run.
A pull request the reader saw leave draft at the readied head before the push is never set back by the fallback: the
push came after the Ready, the session's or a person's own.
A person's or a session's Ready of the new head is never undone either.
`hub.core_pull_change` names no actor, and with the reader's deliveries the race's own change to false comes right after
the newer head, so the fallback tells the two apart by what follows the newer head from the Ready's claim on
(`readying.SEEN_READY`): a draft change back to draft (any Ready after it is someone else's), or a change to false later
than `readying.CLAIM_WINDOW` after the end of the hub's write, records nothing.
Remaining case of the fallback: a reader that lags more than `CLAIM_WINDOW` behind the write (a slow delivery, a
reconciliation of 300 s) makes the race look like a person's Ready, and the fallback records nothing; it applies only to
a Ready whose answer named no head and to a link of auto-merge.
The `CLAIM_WINDOW` heuristic is the fallback's alone.
The intent may wait up to `store.LIVE_WINDOW`; right before the write the job records it `stale` when the reader saw a
draft change of the pull request at or after the intent was recorded other than the race's own (a change to true, or
another change to false), or when the new head got its own clean reviews
(`readying.refusal_of` is None, `prflow.ready._reviewed`); missing facts of the new head never keep it ready.
A Ready never ends silently: when the newest hub Ready of a head ended without the write (`stale`, `refused:<code>`,
`failed`, or not run within the window; `readying.failed`) and the link's auto-merge state marks that head readied -
auto-merge's own Ready, or a session's, whose acceptance marks it (`readying.record`) -, the hub tells the task the
event `not_ready` (code `merge_outdated` or `upstream_error`, audited `pr.auto_merge`) and wants the Ready again under
a new attempt.
Every `not_ready` of the hub - also with the reasons `stopped`, `ready_writer_unavailable`, `draft_hold` and `ready_reverted` - is told
only through a watching device that announced `ready.hub`, which words it as the hub's Ready.
A runner before WP-29b words the event as its own failed call with the merge account (ask an admin for
`Pull requests: write`, "does not try again"), so through such a device the task is told nothing of it; the event
stays audited (`automerge.store._knows_hub_ready`).
A claim without an outcome (the hub stopped between the claim and the write, or the transaction of the outcome failed)
counts as such an end once it is older than `readying.CLAIM_WINDOW` (120 seconds, the merge executor's lease `merging.executor.LEASE_SECONDS`) while the reader's row still shows the
draft at that head (`unsettled`); a pull request that row shows out of draft was written and is settled by it.
The retries are bounded per head like merges (`automerge.store.MAX_REFUSALS`): auto-merge records at most
`readying.MAX_ATTEMPTS` (3) hub Ready intents of one head, a session's counted as well; the failure that reaches the
bound is told once with the reason `stopped` (a person marks it ready, or a new head starts afresh), and afterwards
nothing is recorded, written, audited or told for that head.
Amended by #3056: a Ready that provably never left the hub (`refused:unsent_<code>`: the rate guard held it, its token could not be had, or no connection was made) is none of these attempts.
The next one waits after it 1, 2, 4, 8 and 16 minutes, then 30 each time (`prflow.plan.unsent_wait`).
While the provider waits out a rate limit, `prflow.ready` leaves a pending Ready unclaimed only with the full writer (`prflow.full_writer`); with the Ready-only writer (`prflow.ready_writer`) it is claimed, ends `refused:unsent_throttled` and uses up no attempt.
Such a Ready needs no compensation, because GitHub never got it.
Amended by #4697: neither is a Ready of which GitHub said nothing about the head an attempt, because such a failure passes by itself (`prflow.store.READY_PASSES`).
These are GitHub's rate limit (`refused:limited_<code>`, `refused:github_429`), a server error (`refused:github_5xx`), no answer in time (`refused:timeout`), a broken connection (`refused:unreachable`), a service that was not available (`refused:unavailable`) and an answer the hub could not read (`refused:invalid_answer`).
The next one waits after it as after one that never left the hub, and the waits of both kinds count together.
The same holds for a pull request without a link (`automerge.unlinked`), which has no state that marks the head readied: the hub records its next Ready only once `readying.failed` finds that the one before ended without the write and its wait is over (`readying.ordered`, `paced`).
A written Ready there is final only until the reader records a change back to draft after it ended (`readying.DRAFTED_AGAIN`), such as after a push of another head: when the pull request then is a draft at the readied head again, the hub records one more Ready, at most `MAX_ATTEMPTS` of a head in all.
Limit: a pull request that leaves draft and becomes a draft again between two reads leaves no recorded change, so the written Ready stays final and a person or a session marks the pull request ready.
The audit row `pr.merge_held` then names `ready_final`, and after used up attempts `attempts_exhausted`, both with `merged_by` `person` (`readying.PERSON_GOES_ON`); while a further Ready may follow it names `draft` with `hub`.
A refusal (a missing permission, `graphql_error`), `stale` and `failed` count as an attempt as before.
Of those that were sent, a Ready that ended `failed`, `refused:github_5xx`, `refused:timeout`, `refused:unreachable` or `refused:invalid_answer` gets the compensation of an unclear one, as above, because GitHub may have carried it out (`prflow.store.READY_UNCLEAR`).
GitHub's rate limit carries out nothing, so it needs none.
Amended on 2026-12-24 ([KONZEPT E-60](../KONZEPT.md#e-60), switch `hub_self_merge`): the hub's own pass without a device (`automerge.hubdecide`) wants such a Ready again by itself before the bound, so a finished draft needs no device's report for it.
It does so only while the facts of the head still want the Ready (`conditions.ready_wanted`), as for the first attempt.
The task is not told of that attempt; its audited `readied` names the code of the one before, and the failure that reaches the bound is still told through a device's report.
Since 2026-12-26 the hub wants such a Ready only for a pull request of an admin ([ADR-695](695-auto-merge-per-task-and-pull-request.md), addendum of 2026-12-26).
A Ready that happened is never told as failed: when any hub Ready of the head was written (`done`, also an older one
than the newest), or the reader's row no longer shows an open draft at that head (a person marked it ready
meanwhile), `readying.failed` finds no failure.

### 3. Auto-merge's Ready is the hub's write as well

When auto-merge wants a finished draft ready (`conditions.ready_wanted`), the hub records the same `hub` intent for exactly the head (`automerge.store._readied`, `readying.ordered`) instead of ordering a device; the answer's `ready` stays null.
`readying.ordered` applies the same rule as H3e (no person's hold as ADR-1905 reads it, fresh facts, the reviews); no session's account is named there, so bots and apps - the merge account's App among them - hold nothing and every person's event holds.
Where a person's hold stands (`readying.HELD`), the head stays marked readied and the task is told once per head (`not_ready` with the reason `draft_hold`, audited) that only a person's Ready ends it, never a silent stall.
Where the hub cannot write for the organization, a runner of version 7 or later that did not announce `ready.hub` gets the `ready` order of before WP-29b, which it judges with its own rule and the hub's Review 2 model (`automerge.store.orders_ready`).
Amended by ADR-1932 (#2104, amendment of 2026-12-22 "The gates are central", point 3): a runner below 7 or of an unknown version gets no `ready` order; as for a runner with `ready.hub`, the head stays marked readied and `not_ready` with `ready_writer_unavailable` is audited once per head.
A runner that announced `ready.hub` writes no Ready: there the head stays marked readied and the task is told once per
head (`not_ready` with the reason `ready_writer_unavailable`, audited) that a person marks it ready; once the hub can
write for the organization, the head is wanted again (below, section 5).
Otherwise, when the hub records nothing, it forgets the Ready and wants it again on the next report.
A runner of this change ignores an older hub's `ready` order and hands its `readied` notice only when no such order came with it; it writes no notice of its own for it (E-88): the updated hub finds the head without a hub Ready and writes the Ready itself (`readying.failed`, `orphaned`, section 5).

### 4. Nothing of the rule stays on the device

`ready_rule.check`, `need_of`, `hold_of`, `own_accounts`, `refusal`, `permit` and `automerge.ready` are removed; `ready_rule` keeps only the texts of the codes a device still gives (`new_pull_not_draft`, `ready_not_permitted`).
`ready_shapes` stays as the backstop: no permit for a Ready write is ever set, and `markPullRequestReadyForReview` left the allowlist of mutations, so the GitHub client refuses every Ready write of a runner.

### 5. Any release order (ADR-1932)

The hub cannot see the parameters of an older runner's operation, so H3e is gated on the feature (`compat.FACTS` `GATED`, as `review_once` of ADR-1145).
As decided on 2026-12-21, a registration without `ready_target` from a runner that did not announce `ready.hub` - every release without the raise file `ADR-1939.json` of this change - was decided as before, never refused for the missing field; such a runner still enforces its own old Ready rule on the device, which the runner release of this change removes.
Amended by ADR-1932 (#2104, amendment of 2026-12-22 "The gates are central", point 3): such a registration passes only from a runner of version 7 or later, whose own Ready rule takes the hub's Review 2 model (`review2_models`).
From a runner below 7 or of an unknown version it is refused `runner_outdated` (`readying.refuses_below_gate_work`), because that runner's Ready rule would judge Review 2 with the base's `review2_model`.
The version is read with the device's features in the registration's one read of the device (`features.features_and_version`); `MINIMUM` stays 6, so such a runner's VM work goes on.
A runner that announced `ready.hub` gets H3e from the hub's facts, whatever version it reports: its update without `ready_target` is refused fail closed with the check's own `params_invalid`.
A runner of this change towards a hub before it (`limits.api` below 9) names no target and writes no Ready: `draft` false is refused on the device with `ready_rule=hub_outdated` until the hub is updated, and an older hub's auto-merge `ready` order is left alone; every other update goes through as before.
Where the hub can write for the organization, the auto-merge path does not depend on the runner: a hub of this change
writes Ready itself and orders no device, whatever runner watches the link.
A Ready an older hub ordered a runner of this change is not lost after the hub update: that runner ignored the order,
so the link's state marks the head readied while no hub Ready of it exists; the updated hub finds exactly that
(`readying.failed`: `orphaned` - no hub Ready of the head, the reader's row shows the draft at that head, and the hub
can write for the organization) and wants the Ready again in the same report, once, after which the bound above
applies.
It does so only when the reporting device announced `ready.hub`: a runner before this change carried out the older
hub's order itself and told its own failure, so its head stays as it was.
Amended by ADR-1932 (#2104): it does so as well for a runner below 7 or of an unknown version, which gets no `ready` order (`automerge.store._ready_failed`).
The same holds for a head the hub had no writer for (section 3) once the writer is there.
`MINIMUM` of `agent_hub.device.runner_version` does not change (ADR-1932).
`agent_hub.device.features.MAX_FEATURES` stays 52, the bound ADR-1776 set for `run.placed`: with `ready.hub` the
largest announcement, a fully configured central executor's, is 49 tokens, which a hub of 52 keeps whole; a hub of the
bound 48 before ADR-1776 would cut its sorted last token, `vnc`.
There is no feature switch for the removal.
Its runner raises the version by one raise file, `runner_raises/ADR-1939.json` (kind `rule`, the same bytes in
`agent_hub` and `agent_runner`), as the amendment of 2026-12-22 to ADR-1299 asks: the frozen raises 2 to 11 stay in
`RAISES`, and the version is 11 plus the number of raise files - one more with this change than without it, whatever
order it merges in with other raises, since each adds a file of its own and none takes a number; the text names no
number of its own (the two lines under `Depends on` of #2096, `CONTRIBUTING.md`).
The merge order is free as well (the orchestrator's decision of 2026-12-22): `MINIMUM` never rises for a raise of the
kind `rule`, and the hub decides nothing by the runner version (H3e is gated on the feature `ready.hub`).
Amended by ADR-1932 (#2104): gate work is decided by the runner version as well - H3e and auto-merge's `ready` order refuse a runner below `policy.GATE_WORK_MINIMUM` (7) or of an unknown version -, while `MINIMUM` stays 6 and decides no gate work.

## Consequences

- No release order: the hub and the runners may be released and merged in any order (section 5).
  Until both carry this change, a session on an older runner of version 7 or later keeps the device's old Ready rule, and one on a newer runner towards an older hub cannot take a draft out of draft (`hub_outdated`).
  Since ADR-1932 (#2104), a session on a runner below 7 or of an unknown version is refused `runner_outdated` for every `github.update_pull_request` and gets no `ready` order; the device must be updated, and its VM work goes on (`MINIMUM` 6).
- The hub marks ready only pull requests of the repositories its reader keeps (`hub.core_repo` coordinated); elsewhere a person marks them ready (`not_coordinated`).
- The session's result of `draft` false still shows the draft: the hub writes it moments later.
- Until a writer of the coordinator role is registered for an organization (`prflow.live.WRITER`), the hub writes no
  Ready there: every Ready is refused or told `ready_writer_unavailable`, and a person marks the pull request ready.
- A push in the moment of the hub's Ready leaves the newer head ready only until the reader has caught up and the
  job's next pass sets it back to draft (section 2), for every pull request the hub readied and also after a second
  push: GitHub's answer to the Ready names the head it marked, and a reader however far behind (within
  `store.LIVE_WINDOW`) only delays it.
  A Ready answered without that head, or whose outcome does not say whether it wrote, is compensated by the job as
  well, from the reader, for every pull request, and no lag of the reader ends it; the fallback of auto-merge's link
  only adds the task's tell (and its own `CLAIM_WINDOW` heuristic, section 2, for what it records itself).
- A failed Ready is told through auto-merge's answer to the device that watches the link; a pull request no link of auto-merge watches is not told (its session reads the pull request).
- ADR-1191 section 6 at a volume like production's (`tests/platform/hub/operations/test_readying_volume.py`, figures
  in the pull request): every new statement - the task's own pull request, the mark of its links, the newest
  Ready of a head, the count of its attempts, the device's features (read once per registration) - in fractions of a
  millisecond; the job's page of pending intents on the partial index `core_pull_intent_hub` grows with the run
  hub Ready intents of its window.
  Auto-merge's report reads the Ready of all its links that mark a head readied with one statement per kind
  (`readying.Looks`: `NEWEST`, `SHOWN`, `COUNTS`, `READIED_BEFORE`, `REVERT_RECORDED`), not per link, and the
  device's `ready.hub` once per report; a record of the fallback is made only in its link's own look
  (`docs/platform/hub-call-inventory.md`, V17).
- `limits.api` 9 follows ADR-1905's 8; merged before #1905, a runner of #1905 would send `merge_target` to a hub that does not know it, so #1905 merges first.
