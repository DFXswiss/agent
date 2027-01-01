# ADR-2032: The stored webhook deliveries replace the reads at GitHub

Status: Proposed (2026-12-22); the decision of step 2 of rule [E-94](../KONZEPT.md#e-94) and the inventory that rule [E-93](../KONZEPT.md#e-93) asks for.
It changes no code, no runtime behaviour, no permission and no secret by itself; the implementation follows in the work packages of section 9.
Amended on 2026-12-23: the open decisions O-2 and O-3 of section 10 are decided, both yes as recommended; the other open decisions stay open.
Amended on 2026-12-24 (#2403): the packages follow [pull-request-records.md](../pull-request-records.md), without a comparison phase (sections 3.7 and 9).
Amended by [ADR-3765](3765-the-platform-decides-who-reaches-a-repository.md) (2026-12-28): decision O-2 keeps that the facts lie in the clear for every repository; readable they are by the members of a workgroup the repository is assigned to and by admins, no longer by every member of the mapped organization.

- [KONZEPT](../KONZEPT.md): [E-94](../KONZEPT.md#e-94), [E-93](../KONZEPT.md#e-93), [E-88](../KONZEPT.md#e-88), [E-87](../KONZEPT.md#e-87), [E-83](../KONZEPT.md#e-83), [E-67](../KONZEPT.md#e-67), [E-66](../KONZEPT.md#e-66), [E-62](../KONZEPT.md#e-62)
- Deviates from DESIGN.md: no
- Summary: The hub builds one model of GitHub's state from the deliveries it stores and answers every question about that state from the model.
  A request to GitHub remains only for a write, for content, for a fact no delivery carries, and for the proof that no delivery is missing.
  Every replaced read first runs in comparison with the model and is removed only after the comparison showed no difference.

(Numbered after its pull request, `adr/README.md`.)

## 1. The order and what it means

The owner on 2026-12-22, in his words: "jetzt muss ein vollständiger plan erstellt werden auf welche abfragen wir verzichten können in dem wir die webhocks effizient nutzen".
And: "es muss vollständig gedacht werden für maximale nutzung der webhocks um die github pings maximal zu reduzieren bei gleich bleibender qualität".

- The aim is the smallest number of requests to GitHub that the platform can reach with the deliveries it already receives.
- The condition is the same quality: nothing a session, a gate, a merge, a person or a page gets becomes less correct, less complete or later than today.
- [ADR-1937](1937-the-hub-takes-every-github-webhook-event-and-stores-every-delivery.md) decided step 1, receive and store, and left step 2 open in its section 7.
- This decision is step 2.
- Rule E-93 names as open "an ADR with the complete inventory of all reading places and the division into pull requests".
- This decision carries that inventory for every request to GitHub, and its work packages are that division for every read a delivery can replace.
- The reads that stay after it are listed with their reason in section 5, so E-93's remaining gap is a named list and no longer an unknown.

## 2. The inventory

The plan [github-request-inventory.md](../github-request-inventory.md) holds the complete inventory, read from the code at `develop` `a3896471`.
Its parts list every call site with file and function, so each line can be checked against the code:

| Part | Rows | File |
|---|---|---|
| The hub, the CLI of the platform and the legacy hub | H-01 to H-100 | [hub.md](../github-request-inventory/hub.md) |
| The runner's client and its session operations | R-001 to R-139 | [runner-operations.md](../github-request-inventory/runner-operations.md) |
| The runner's background work and the CI controller | B-001 to B-096 | [runner-background.md](../github-request-inventory/runner-background.md) |
| Every other component | X-001 to X-238 | [other-components.md](../github-request-inventory/other-components.md) |
| Which delivery carries which fact | tables A to I | [webhook-facts.md](../github-request-inventory/webhook-facts.md) |

Completeness is shown by the exit functions: every request leaves through one of the functions the plan's section 1 names, and each part lists every caller of them.

## 3. Decision

### 3.1 One model of GitHub's state, on the hub, written only from stored deliveries and from the synchronizer's own reads

- The hub keeps one model of GitHub's state in tables of its own, the mirror (`hub.gh_*`, plan section 4).
- One job, the projector, reads `hub.github_delivery_raw` in the order of `seq` from a position of its own and writes the mirror.
- It runs after the delivery is stored and outside GitHub's request, like the relay of ADR-1937 section 4.5.
- The projector reads every event, not the eleven that `deliveries.EVENTS` routes.
- The mirror covers every repository whose deliveries the hub accepts, not only the core repositories of [ADR-1137](1137-the-hub-keeps-the-pull-requests-of-the-core-repositories.md).
- The mirror is the synchronizer of E-93 in its final form: deliveries are its first source, and its own reads are the rest.
- The tables of ADR-1137 (`hub.core_*`) are compared with the mirror in the packages S3 to S6, are written from the mirror from S7 on, and stop being read in S12, when the routes read the mirror; their rows stay.
- All of it runs on the hub ([E-88](../KONZEPT.md#e-88)); no device builds, holds or decides any part of the model.

### 3.2 A delivery carries the fact; it is no longer only a signal to read again

- Today a delivery mostly tells a reader to ask GitHub again: the pull reader reads the whole pull request after a comment, and the device reads the checks after a check event.
- From now on the payload is the fact wherever GitHub's documentation and the stored deliveries show that it carries the fact completely ([webhook-facts.md](../github-request-inventory/webhook-facts.md)).
- This changes the sentence of ADR-798 A1.5 that an event only says that something changed, and the sentence of ADR-1661 section 2 that an event only tells the hub to read again.
- Their concern stays answered: only a delivery whose signature verified for an active hook is stored, so a forged event never reaches the model.

### 3.3 Every read gets one of three verdicts

- (a) Replaced completely: the fact comes from deliveries, and the read is removed.
- (b) Replaced except for a reconciliation read: the fact comes from deliveries, and one read with a stated interval or a stated trigger remains.
- (c) Not replaceable: no delivery carries the fact, and the read stays, asked once per immutable key or once per event that can change it.
- The plan's section 2 gives the verdict for every row of the inventory, with the events and payload fields for (a) and (b) and the reason for (c).
- A row outside the platform's budgets (a person's command, the legacy hub, a workflow with its own token) gets its verdict too, and beside it its scope and what the plan does with it, "not planned" or, for a request of this repository's own automation, "stays": the plan removes requests the platform's identities send.

### 3.4 Completeness is proven on the list of deliveries, not fact by fact

- GitHub keeps for every hook the list of its deliveries with the delivery ID, the event, the action, the repository and the answer it got.
- The hub compares that list with its stored rows every 30 seconds per hook and asks GitHub to send again every delivery it does not hold (W3 of ADR-1937, pulled forward and run far more often than its once a day).
- One cheap request per hook thus proves for every fact at once that nothing GitHub listed was lost, where today each consumer proves it for itself with its own poll.
- GitHub says that a delivery can take minutes to be sent and to appear in that list, so the list is no bound on time by itself; the signals of section 3.5 and the anchor of section 7 are.
- A delivery the route refused for its size can be fetched by this job from GitHub's record of the delivery and stored in bounded parts, outside any request.
  Such a body is authenticated by the call to GitHub and not by a signature, and it is GitHub's parsed copy, not the bytes sent; storing it is open decision O-10.
- A listed delivery the route refused for its owner, its headers or its body is recorded as settled with that reason and is not asked for again; one refused for its signature stays missing and raises the alarm.
- A delivery GitHub cannot give again is recorded as a gap with its repository, and the synchronizer reads that repository's state instead.

### 3.5 Every fact knows whether it is current

- Every row of the mirror carries the delivery that wrote it, GitHub's own time of the fact and the time of the write.
- Every owner and hook carries its state of health: the time through which the list of deliveries was compared, the projector's lag, the lag of the newest deliveries by their true event time, and the missing echoes of the platform's own writes per family of events.
- A fact is current when its hooks are healthy, the projector has no lag, the row carries no reason, its table is marked complete for its repository and its repository is in the anchor's scope (section 7).
- A fact that is not current only because its repository is outside the anchor's scope carries that as a standing reason and starts no read of the synchronizer; its consumers, the sessions and the device's rounds, keep the reads of today.
- A fact that is not current carries its reason in the database, as E-93 point 4 asks, and the synchronizer reads it.
- While an owner is not healthy, every consumer falls back to what it does today: the synchronizer reads that owner's listed repositories every 60 seconds, and a session's read is a direct read.
- So the quality is today's in every state the hub can detect, and the plan's section 5 says for each consumer what its degraded mode is.

### 3.6 Reads that remain are asked once, by key or by event

- A fact GitHub computes on demand is read when a delivery says its inputs changed, never on a timer: whether a pull request can be merged, after a `push` to its head or to its base, once per pair of head and base commit.
- A fact of an immutable key is read once and kept: the files and the commits of a pull request per head and merge base, a comparison per pair of commits, a commit's parents and verification, the annotations of a finished check run.
- Such a read is started by the delivery that creates its key or by a change of the mirror's own rows, not by a consumer's call (E-93 point 3).
- The exceptions are named and are the owner's to decide: the reads of O-8, and the reads of O-9, which a decision before it is stored as allowed, a merge about to be sent, a registered wait or a key no delivery can create start.
- Four reads cannot be given to the synchronizer: the tip of a branch immediately before a forced update of that branch, a tag for which no delivery is held, a ref of a fork whose owner has no hook, and what a person's token itself may do in a repository.
- Whether they stay reads of their operation is open decision O-8, because E-93 point 3 excludes a read an operation triggers and only the owner decides an exception.
- A file the rules read at a branch's head is read again only when a `push` to that branch names its path, and the hub keeps the parsed result, never the file ([E-67](../KONZEPT.md#e-67)).
- A fact that events report only in part is kept until an event that can change it arrives: the rules of a branch, the repositories of an installation.
- The permission of a person is read at the delivery that needs it: an approver's at the delivery of that person's review, and a command author's at the command's delivery, never from a kept answer.
- While an approval counts for an open pull request the synchronizer reads the approver's permission again every 300 seconds and at a membership event, and a permission whose read is older carries a reason.

### 3.7 Compare first, remove afterwards

- Every replaced read first runs in comparison: the read still goes out as today, its answer is compared with the mirror's, and every difference is counted by cause and shown.
- The mirror's answer is used for nothing before its comparison passed.
- A read is switched to the mirror after seven consecutive days without an unexplained difference, and its code is removed one release later.
- The comparison is a new capability and stands behind the feature switch of its package; a defect it finds in today's code is fixed without a switch.
- Amended on 2026-12-24 (#2403): no package has a comparison phase or a comparison week.
  A package replaces a read directly behind its own switch, or it is deferred; the rules above bind no package any more.

### 3.8 Texts stay in the delivery; the model points at them

- The mirror keeps facts: identities, states, names, times, counts, commit IDs and paths.
- A text (the body of a pull request, a comment, a review) stays only in the stored delivery; the mirror keeps the `seq` of the delivery that holds the newest text and its digest.
- A code excerpt of a delivery (a diff hunk of a review comment) is never copied out of the stored delivery (E-67, which E-94 changed for the deliveries only).
- What the platform derives from a text at projection time is a fact and is kept: the run, the head, the defects and the model of an A38 review comment, and the declared auto-merge class of a pull request text.
- A text that no stored delivery holds (an object from before the hook, or one settled by a read) has no place under this rule, so a read that returns such a text stays a read at GitHub.
- Keeping such texts, and serving a text within 100 ms without parsing a stored body, needs a table of texts, which is open decision O-7.

### 3.9 Who reads the model and the stored bodies

- Every consumer reads the mirror through the Agent API, and the frontend reads nothing else; the routes are in the plan's section 4.
- A GitHub owner belongs to the platform organization that connected it, and the members of that organization read its facts, as ADR-1137 section 8 says for the core repositories.
- A session reads the facts of a repository when its task's organization owns the mapping and its GitHub identity is an App installation that holds the repository.
- What a session under a person's account reads is open decision O-6, because no delivery says what an account may see and only the owner decides an exception to E-93.
- No route serves a stored delivery as such (ADR-1937 section 4.9 stays).
- A text is served only as part of its object, through that object's route, to the readers of that object.
- That the facts of every repository of a hooked owner lie in the clear in the model, readable by every member of the mapped organization, also where GitHub itself would show a member less, is decision O-2 of section 10.
  Amended on 2026-12-23: decision O-2 is yes.

### 3.10 The limits stay

- The webhook route does not grow: it verifies, stores and answers, and the projector does everything else outside the request.
- Every Agent API call and every statement behind it stays within 100 ms on every request ([E-87](../KONZEPT.md#e-87), ADR-1191); the projector's own statements are held to the same bound.
- The projector applies one delivery per transaction with a bounded number of indexed statements and never computes over a whole table.
- The hub deletes nothing ([E-66](../KONZEPT.md#e-66)): the mirror's overwritten rows go to `hub.row_history`, and the plan's section 9 bounds their growth.
- Amended on 2026-12-22 (S3a, #2110): the tables written only from deliveries are of the class `projection` instead, rebuilt from the append-only `hub.github_delivery_raw`, each row naming its delivery in `seq`; the plan's section 4.1 gives the reason.
- Amended on 2026-12-23 (S3a, #2110): unlike the other tables of the class `projection`, the mirror's are not rebuilt by `agent-hub rebuild-projections`, whose one transaction holds an EXCLUSIVE lock on every mutable table: a replay of every stored delivery there would hold every hub write for a time without bound.
  Their own projector rebuilds them on an operator's request (`agent-hub ghmirror rebuild`, `agent_hub.ghmirror.rebuild`): it empties them in batches and replays the stored deliveries in its normal steps, one transaction each within 100 ms, and the comparison pauses meanwhile.
  The class stays `projection`, the nearest of `agent_hub.storage.history`: the rows are rebuilt from an append-only log, by another rebuilder than the class's others.

### 3.11 An act that cannot be taken back is confirmed by one read

- Before the hub stores that a pull request may be merged or made ready, the synchronizer reads that one pull request at GitHub once, with every per-pull field the anchor of section 7 compares.
- A difference to the mirror stops the act, gives the pull request a reason and starts one full read of it.
- The read is started by the mirror's own change, each time the derived decision of a pull request would turn to allowed and before it is stored as allowed, and again before the merge executor sends a merge whose last confirmation is older than 60 seconds.
- It closes the one gap no signal closes in time: deliveries of one kind that GitHub holds back while the others arrive.
- A session that waits for the checks of a commit registers its wait, and the synchronizer reads the rollup of all waited heads in one query every 60 seconds until each wait ends, where today's fallback is one poll per wait after 10 minutes, or after 60 seconds without a live hook.
- Both are reads at GitHub that a decision or a wait starts, which E-93 points 3 and 4 exclude; they are open decision O-9, and without them the anchor at 60 seconds is the only bound.

## 4. What the hub keeps

The plan's section 4 lists every table of the mirror with its source events, its key and its order rule.
In short: repositories and installations, refs and commits, pull requests with their labels, reviews, comments and threads, check suites, check runs, statuses, workflow runs and jobs, issues, releases, deployments, rules, hooks and the health of every hook.

## 5. What cannot be replaced

| Fact | Why no delivery carries it | What remains |
|---|---|---|
| Whether a pull request can be merged | GitHub computes it on demand and sends no event when it is known | one batched read per pair of head and base commit |
| GitHub's word for the merge state | it also depends on checks, reviews and rules | the hub derives its own word, as it does today for a brief read |
| Files and commits of a pull request, comparisons | no payload lists them | one read per head and merge base, kept |
| The tip of a branch before a forced update | a delivery is as old as its lag | the direct read of the operation (O-8) |
| A tag pushed with more than two others | GitHub sends no event | the direct read for a tag without a held delivery (O-8) |
| A ref of a fork whose owner has no hook | no delivery arrives | the direct read of the operation (O-8) |
| What a person's token may do in a repository | only the token's own request answers it | the direct read of the operation (O-8) |
| An object or a text from before the hook | no delivery exists | the import, and for a text the read at GitHub (O-7) |
| File contents, trees, archives, bundles, pushes | content, which the hub never stores | the transfer itself |
| Parents and verification of a commit | `push` omits both | one read per commit, kept |
| Annotations and logs of a run | payloads carry a count and a link | one read per finished run, logs on request |
| Evaluated rules of a branch | events carry definitions, not the evaluation | one read after each rule event |
| Tokens of an installation | a token is issued, not announced | one exchange per token lifetime |
| Every write | a write is an act | the write, confirmed by its own delivery |

## 6. Correctness

The plan's section 5 names for every way a delivery goes wrong the mechanism and its test.
The rules in short:

- Twice: a delivery ID is stored once, and the same change over two hooks is applied to the same row by GitHub's own identifier, so the second application changes nothing.
- Out of order: every object has an order rule (its `updated_at`, its status rank, a ref's chain of `before` and `after`), an older fact never overwrites a newer one, and a tie the rule cannot decide is settled by one read.
- Never: the comparison of the list of deliveries finds it within 30 seconds of GitHub listing it.
- Late: the lag of the deliveries, the missing echo of an own write and the confirming read of section 3.11 show it; the anchor bounds it.
- Not at all at GitHub: the anchor reconciliation of section 7 bounds what no list can show.
- Hub down: GitHub's list still holds what it could not deliver, and the hub asks for all of it at its start.
- Empty model: a repository is imported once with the reads of today before its facts are used.
- A new or changed event: every body is stored whole, the projector ignores what it does not know and counts it, and a later version can project the stored rows again.

## 7. The anchor reconciliation and its interval

- One read stays as the bound for what neither the list of deliveries nor any signal can show: a change for which GitHub never created a delivery.
- It compares per repository what today's reconciliation compares and more: the open pull requests with their head, base, state, draft, time of change, labels, counts of comments and reviews, whether each can be merged, the review decision and the rollup state of each head; the heads of the listed branches; the count of open issues; and the repository's default branch and merge settings.
- It runs for the repositories the hub's reader lists today; a fact of any other repository is never current for a gate, and a session's read of it stays as it is today.
- While a package is in comparison it runs every 60 seconds, as the reconciliation of ADR-1137 does today, and is itself the measurement of the model.
- If the owner decides O-1 so, it runs every 900 seconds for a healthy owner after the comparison, and every 60 seconds for an owner that is not healthy.
- A difference the anchor finds that no signal announced returns that owner to 60 seconds for 24 hours and raises an alarm.
- The justification of 900 seconds is the measurement, not an assumption: the interval is stretched only after seven days in which the anchor found nothing the signals had not already shown.
- The stretch is open decision O-1 of section 10, because it is the one place where a fault no signal shows is corrected later than today.
- Until the owner decides O-1 the anchor stays at 60 seconds, and the saving of section 8 is counted with 60 seconds.

## 8. The saving

The plan's section 6 gives the requests per hour today and after for every item, per resource and per class, from the measured baseline of 2026-12-22 and the timers of the code.
The largest savings are the device's background rounds and the CI controller's poll; they come in the last packages, because they need the whole model, and the plan's section 8 says what the earlier packages add meanwhile.

## 9. Work packages

Each package is one pull request with a Review 1 and a Review 2; production keeps working after each, and each can be released and rolled back alone.
The plan's section 8 gives for each its change, its tests, the measurement that confirms its saving, its comparison and the reads it finally removes.

| Package | Content |
|---|---|
| S0 | the baseline measured per call site, on the instrument of #1914 |
| S1 | the comparison of the list of deliveries every 30 seconds with redelivery (W3) and the health of every hook |
| S2 | the hook kinds and the missing events (W2), so every owner's deliveries arrive |
| S3 | the projector, the import and the mirror's tables for repositories, pull requests, comments and reviews, in comparison |
| S4 | checks, statuses, workflow runs and jobs in the mirror, in comparison |
| S5 | refs, commits and installations in the mirror, in comparison |
| S6 | the reads by key and by event of section 3.6, the confirming read of section 3.11 and their kept answers |
| S7 | the pull reader's reads after a delivery end, and its reconciliation becomes the anchor |
| S8 | the merge facts, the release facts, the stages and the build heads are taken from the mirror |
| S9 | the session operations that read facts are answered from the mirror |
| S10 | waiting for checks and the CI controller's poll are driven by the mirror |
| S11 | the remaining device rounds take their state from the mirror and stop reading |
| S12 | the read routes read the mirror, and the anchor is stretched if O-1 is decided so |

Amended on 2026-12-22: S0 (#2065) measures per call site without #1914, which is not merged: a counter in the hub process per exit, job, resource, endpoint and outcome, and a meter the textfile shows for the CI controller and the central builds;
#1914 measures each credential per hour and composes with it without a common line ([github-request-inventory.md](../github-request-inventory.md), section 8, S0).

Amended on 2026-12-22: S1 is delivered in three parts (S1a the comparison and the hook health, S1b the echo of own writes, S1c the redelivery); S1a (#2090) builds the comparison, the hook health, the route and the alarms for the webhooks of the GitHub Apps the hub holds the key of, behind the switch `github_delivery_ledger`;
the organization webhooks wait for O-3, and the echo of own writes is the named second step S1b ([github-request-inventory.md](../github-request-inventory.md), section 8, S1).

Amended on 2026-12-22 (#2092, Review 1): S2 narrows its row "so every owner's deliveries arrive" and ADR-1937 section 4.3 ("every owner that installed the App").
An `app` hook speaks only for an installation a public organization of the platform bound, which is that organization's unverified choice; until S5 replaces it by GitHub's own installation facts (`gh_installation`), an `app` hook's deliveries are stored and fed to the platform devices' sealed feed but never handed to the pull reader (`agent_hub.webhooks.relay.APP_HOOK_HANDOFF`).
With S2 alone the deliveries of owners without a hook of their own are stored for S3's projector and import and feed no reader; S2's measurable effect is that the refusal reason `owner` disappears for bound installations.
Amended on 2026-12-23 (#2177): S1b measures the echo of the hub's own writes in comparison only, behind the switch `github_write_echo`, in the hub process and without a statement ([github-request-inventory.md](../github-request-inventory.md), section 8, S1).
The missing echoes of section 3's health are measured so for the hub's writes only: a session's write runs on a device with its parameters sealed, so the hub cannot know its object.
Amended on 2026-12-23 (decision O-3, section 10): the permissions of the App are decided, but the list and the redelivery of the organization webhooks need the exception from E-62 and KM-36, which stays open until [KONZEPT E-62](../KONZEPT.md#e-62) names it; S1c builds nothing that needs it before then.
Amended on 2026-12-23 (#2299): `github.get_pull_request` asks GitHub for the pull request once per operation, with the brief query or with REST.
A `mergeable` GitHub still computes is answered `null` (unknown) and is not read again in the same operation; a session reads it again with a later operation, and `null` never counts as free of conflicts.
This removes the device's repeated read of this operation (R-026, R-027 of [runner-operations.md](../github-request-inventory/runner-operations.md)); it replaces no read by the mirror, so section 3.7 does not apply to it.
Amended on 2026-12-23 (#2318): S4 is built without its comparison, by the owner's decision of 2026-12-23 to drop the comparison phase of S4.
The tables of check suites and jobs and a table of the derived state are not built either ([github-request-inventory.md](../github-request-inventory.md), section 8, S4, #2256).
S4 (#2256) builds the tables of check runs, statuses and workflow runs and the read function `head_checks`, which answers `unknown` while the data is missing or not current (E-93).
What the row "in comparison" names for S4 is not built: none of the comparisons and measurements the plan names for S4 ([github-request-inventory.md](../github-request-inventory.md), section 8, S4), and so no clean days of section 3.7.
Section 3.7 stays as it is: what gates the use of S4's answers, now that its comparison is not built for S4, is not decided here and is left to the plan's amendment (task #2596) or to the owner.
Amended on 2026-12-23 (#2313): `github.commit`, `github.merge_base` and `github.rebase` read a commit's tree and its files with one request, `GET /repos/{r}/git/trees/{commit}?recursive=1`, whose answer names the root tree.
Corrected on 2026-12-24: GitHub names the commit in that answer's `sha`, not the tree, so the runner takes the tree the listed entries make; a listing GitHub cut is refused as `size_exceeded` without another request.
The read of the commit before it (R-084, R-095 and the first request of R-103) is no longer sent; the answer is an object named by its SHA and kept as before, so section 3.7 does not apply either.
Amended on 2026-12-23 (#2187): S1c asks GitHub to redeliver the missing deliveries of the App's webhooks behind the switch `github_delivery_redelivery`, bounded per App's JWT, the identity GitHub counts them against: 4 a pass and 240 in the estimated rolling hour, which lets a real 60 minutes hold up to 360 at a run every 30 seconds and always fewer than 480, below GitHub's 500 an hour.
S1c lists and redelivers no organization webhook, since that needs the exception from E-62 and KM-36 that is not granted.
So the plan's bound of 90 seconds from the listing to the stored redelivery holds for the first 4 of a pass, and a larger burst takes longer ([github-request-inventory.md](../github-request-inventory.md), section 8, S1).
Amended on 2026-12-26 (#2887): a missing reading of the App's remaining budget no longer slows the ledger to one page and one redelivery a pass, which left missing deliveries of a busy webhook open for hours.
While GitHub's answers name no budget, the ledger's own bound stands in for the floor: at most 2 040 requests of its own in any 60 minutes per App, the most its design sends, counted in the hub process.
A missing reading is therefore no reason of an unhealthy webhook any more; a reached bound shows as `throttled` ([github-request-inventory.md](../github-request-inventory.md), section 8, S1).

Amended on 2026-12-24 (#2403): the packages follow [pull-request-records.md](../pull-request-records.md) and are planned for the switch `records_decide` on; while it is off, everything works as today.
No package adds a mirror, a comparison, a cache or batching for A38 review comments, local CI reports, visual reviews, closing comments or notices; other pull requests (#2345, #2347) convert those places, and no package changes their files.
In S7 to S12 the review facts come only from the records and the review columns of the hub; comments people write by hand, review threads, ordinary GitHub reviews, the release evidence and the owner's Review 2 waiver stay GitHub facts.
A row ends with the records only where the code on develop proves it or the concept names its replacement; such rows stand in the section "Rows that end with the records" of [hub.md](../github-request-inventory/hub.md), [runner-operations.md](../github-request-inventory/runner-operations.md) and [runner-background.md](../github-request-inventory/runner-background.md), and every other row stays.
No package has a comparison phase (section 3.7); the comparison drafts #2250, #2251, #2253 and #2254 are deferred as they are, and S3b-2 (#2258) is finished as it is and not extended.

Amended on 2026-12-24 (#2403), the order of the packages: the order of the plan's section 8 ("Order and dependencies") is replaced by the order below, which follows the counts measured there.
A package is built only where it relieves `core`, the quota resource that runs out; one that saves only `graphql` requests is not built for now.
Each figure is derived from the measured counts as the most `core` requests an hour it removes; the plan's section 8 gives the arithmetic.

The review facts of merged pull requests (B-035, R-061) end with the records, about 390, in no package of this plan.

1. The conflict watch reads the title and text the hub asks for from the round's query (#2442, merged): `core`, at most about 498, an upper bound until the split by caller is measured.
2. The outcome rounds' state from the hub (switch `rounds_from_hub`): `core`, about 144; the code caps it at 240 per device.
3. The first read of `github.update_pull_request` from the hub's facts (switch `hub_pull_facts`): `core`, at most about 128; it requires first the correction of the hub's hand-off after a push to a base branch, which marked the rows of the pull requests on that base as read without reading them (#2427).
4. S11, the remaining device rounds: `core` and `graphql`, about 115 after step 1, plus the reads of B-032 that step 2 leaves (a close, a link the hub does not serve); it needs the whole mirror.

The ref read of `github.commit` (R-083) stays a read at GitHub, as every read of a writing operation ([session-reads.md](../github-request-inventory/session-reads.md), section 1).
S5 is a prerequisite before every S9 route; S6 is a prerequisite of S8 to S11 and removes nothing by itself; S8 and S10 are not built for now, and B-056 and B-057 stay with S10; S12 is not built, since it removes nothing at once.

Not built:

- The batched read of the merge state (#2385, closed without merge): it saves only `graphql` requests, and the full read H-11 it replaced makes only GraphQL requests.
- S7 for now: the pull reader and its reconciliation read only with GraphQL.
- The installation scope from deliveries (#2251): deferred with the comparison drafts; of its rows, H-03, H-09 and R-025 count against the installation's `core`.
- A round of the conflict watch that reads only the repositories its events named (`keeper_event_scope`): a covered link is read nowhere already, and which uncovered links a round reads the hub cannot prescribe while they stay sealed to it.
- `github.update_pull_request` without its first read R-062: it saves at most one request per update, and the meter cannot show how many.
- `github.push` without the comparison R-090: it saves no request, and the comparison is one per push and also gives the verification of every pushed commit.

`github.commit` keeps the tree listing of its own commit up to GitHub's bound of 100 000 entries, so the next commit on it reads no parent listing R-085 (#2452): `core`, at most about 116, 465 tree reads in four hours.

Proposal, not built: the hub's answer names the merged head, the base and the rule decision of a merged pull request (B-033, B-034, which stay with the records), at most about 170.

Of S10 the moves of B-060 to B-065 and B-067 to B-070 are dropped, and B-056 and B-057 stay in S10; of S11 the move of B-035 is dropped; S12 has no row of the plan's parts.

Amended (#2326), a hardening of step 1 (#2442): a covered link whose title and text the hub asks for is named to the round's `BackgroundPulls` query only once its identity is picked, for that identity's key alone, and a link whose identity is ruled out names nothing.
The query's answer is taken for that judgement only when GitHub had settled the merge state, the answer holds the title, the text and the changed file count, and the author is a user or a bot; every other answer is read with REST as before (note 16 of [runner-background.md](../github-request-inventory/runner-background.md)).
It replaces no read by the mirror, so section 3.7 does not apply to it.

Amended on 2026-12-26 (#3032), a slice of S11, step 4 of the order above, without a switch and without the mirror's tables S11 still waits for:

- The outcome round asks the hub for a pull request of a core repository its conflict watch holds no state of, and takes open, merged or closed, GitHub's time, the merged head and the base from the reader's row (B-032, B-033).
- The hub answers under the rules of the facts of a write (`agent_hub.pulls.device_pull`): a reader that is `ok`, a row at most 120 seconds old and no unread write of the task; every other answer is today's read at GitHub (section 3.5).
- The conflict watch no longer reads a due title and text with REST because GitHub had not settled the merge state or because the link named itself after the round's first query (B-003, notes 17 and 18 of [runner-background.md](../github-request-inventory/runner-background.md)).

Amended on 2026-12-26 (#3054), by the owner's order of that day: the packages this section named "not built for now" are built now as far as the list below names them: of S9b to S9e, S10 and S11, and of S3c, S5 and S6 exactly what those need.
The order's reason is the measurement of that evening: the installation's `core` quota of 7850 requests an hour ran out every hour, and 4277 requests were counted in 17 minutes.
Of these `github.get_pull_request` sent 455 (157 of the pull request, 132 of comments, 128 of files), `keeper` 331 (173 of pull requests), `github.get_checks` 198, the outcomes 166, `github.get_job_logs` 147 and `ci` 108.
The packages are built without a new switch: a read asks the hub first and stays a read of GitHub whenever the hub does not hold the fact or cannot prove that it is current.

- S9b and S9c, the pull request, its comments and its reviews: three routes `GET /v1/device/github-mirror/...` answer an operation of a session of the core organization from the stored deliveries (`agent_hub.ghmirror.sessionread`).
  Two witnesses must agree, the mirror and the pull reader that compares with GitHub every 60 seconds, and nothing that had arrived may wait for the projector.
  The files with their patches stay content at GitHub, asked once per head as the comparison of two commits named by their SHA.
  What this takes from S3c, S5 and S9 differently than planned is in [session-reads.md](../github-request-inventory/session-reads.md), status.
- S9e and the checks of S10: `github.get_checks` with its wait and the runs of `github.get_job_logs` take the checks and workflow runs of a commit from the mirror (`agent_hub.ghmirror.sessionchecks`).
  They are answered only while the mirror's state and counts equal the pull reader's, which is the comparison S4 left open.
  The jobs of a run are asked at GitHub only for the runs with a failed check run; the logs stay content.
- The hub's own reads: a facts build takes a pull request's files from the comparison of its base and head SHA, read once per pair (H-16, H-33, H-46), and a file a repository does not have costs no repeated `404` (H-18, H-19, H-36, H-45, H-50).
  The checks of a draft's head come from the mirror while it is current (`agent_hub.automerge.heldchecks`; H-20 to H-24, H-26, H-29, H-30); a pull request that may merge, and the merge commit, are read from GitHub.
  The hub's own requests are kept per caller and endpoint in `hub.github_call_hour` as `hub.<job>`, at most 100 rows per pass.
- S9b, the list: the open pull requests by their creation of `github.list_pull_requests` come from the pull reader while the mirror names the same ones (`agent_hub.ghmirror.sessionlist`).
- S10, the CI controller: it reads no comments while the hub offers the start of checks as an action, and a file a repository does not have is asked again through the listing of its directory, a request that costs nothing while it is unchanged (`agent_runner.github.absent`).
- S11, the conflict watch and the outcome round: the watch assignment names the hub's own judgement of a due title and text (`text_kept`) and the reader's count of changed files (`changed_files`), so the device sends no B-001, B-003, B-019 or B-020 for a kept text.
  The outcome round reads a repository's approval rule once per round and identity (B-034).

Counted requests per hour, before and after.
"Before" is the count of the 17 minutes from 20:00 UTC of 2026-12-26 times 60/17, so it is a projection of a busy quarter of an hour, not a measured hour.
"After" is the most the hub's answers can leave when they answer every read, from the count per read of the named test; how often the hub may answer in production is not measured yet.

| Caller | Before | Per read, before → after | After, at best | Test |
|---|---|---|---|---|
| `github.get_pull_request` | 1606 | pull 1 → 0, comments 1 → 0, files 1 → 1 per head | 586 | `test_mirror.py` |
| `keeper` | 1168 | due text 3 → 0 | 558 | `test_watch_hub_text.py` |
| `github.get_checks` | 699 | 2 → 0 | 0 | `test_mirror.py` |
| `outcomes` | 586 | rule of three merged pulls 3 → 0 | not derivable | `test_watch_hub_text.py` |
| `github.get_job_logs` | 519 | head, runs and jobs of good runs → 0 | not derivable | `test_mirror.py` |
| `ci` | 381 | comments 1 → 0 per poll, missing file 1 → 0 | not derivable | `test_absent.py` |
| `github.list_pull_requests` | not measured | 1 → 0 | 0 | `test_mirror.py` |
| the hub, rebuild of a draft | not measured | 6 → 0 | not derivable | `test_hubfacts_requests.py` |
| the hub, first build of any pull request (#3107) | not measured | 25 → 23 | not derivable | `test_hubfacts_unchanged.py` |

The 586 of `github.get_pull_request` are its 128 file reads and 38 others of the 17 minutes, and the 558 of `keeper` everything but its 173 pull request reads.
The six measured callers are 1405 of the 4277 counted requests, so this change alone can never save more than a third; the rest is Git data (#3055), writes, and reads this section does not name.
Amended on 2026-12-27 (#3107), on the owner's order: every build of the facts of a merge takes comments, reviews, draft events and checks from the mirror, no longer only the checks of a draft.
[ADR-2939](2939-the-facts-of-a-merge-are-built-by-the-event.md), section "Requests of a build", names what proves the mirror complete for each fact; without the proof GitHub is asked.
A gap of the ledger now names the repository of its delivery (`gh_delivery_gap.repository_id`), and `gh_hook_health.unlisted_until` keeps the end of the newest pause longer than GitHub's list, so a loss stays known after its gap closed.
Amended on 2026-12-27 (intern#800): the webhook route refuses a delivery whose owner it cannot read as malformed (`400`, counted `owner_unread`) and no longer with `403`, so the ledger keeps it as `request` and never as a refusal of another owner.
A push refused for its size is a loss only until the reader's next complete reconciliation.
[ADR-2939](2939-the-facts-of-a-merge-are-built-by-the-event.md), section "Requests of a build", names exactly which gaps are left out and why.
There is no comparison phase (section 3.7): tests prove that the same rows give the same facts, and the read of section 3.11 stays.

Amended on 2026-12-26 (#3069), after a review of #3054: the hub sends five more cases to GitHub, in which its answer could be older than GitHub's.

- A list with an edited review: GitHub keeps the submission time of an edited review, so no order of its texts is known (`gh_review.edited`).
- A read whose event GitHub lists as delivered for its repository, or for none it names, and the hub never stored (`hub.gh_delivery_gap`), since a later delivery hides the gap from the comparison of the times.
  The ledger compares about every 30 seconds, and only while the switch `github_delivery_ledger` is on; so a pull request, its comments and its reviews are answered only once it compared after their newest delivery arrived.
- The runs of a head without any check run: a run that waits for an approval or failed before its first job has none.
- The checks of a branch or a pull request while a delivery that moves its head waits for the reader.
- A change up to 5 seconds after a delivered one: the slack between GitHub's clock and the hub's is 1 second now.

- A commit whose checks run again, or whose workflow runs without an unfinished check run held: the old green result would stand, and both witnesses follow the same deliveries.

A draft whose Review 1 is clean, also by the visual carry, takes its checks from GitHub, since the hub may take it out of draft next.
Where the mirror proves the whole pull request ([ADR-2939](2939-the-facts-of-a-merge-are-built-by-the-event.md), #3107), that proof decides alone; this rule and the lost checks above hold for the drafts it cannot prove.

Amended on 2026-12-27 (#3069), after Review 2 of #3054: the hub answers an operation only with two proofs more.

- The right: that an account sees a repository says nothing about its pull requests, checks or workflow runs, so GitHub's own answer to the replaced read, at most 600 seconds old, is the proof (`agent_runner.github.rights`).
  The owner's aim is kept: one read per account, repository and kind of read in ten minutes stays at GitHub, and an unchanged one costs nothing of the quota.
- The object: the registration of the operation names the digest of what it reads (`hub.operation.mirror_target`), and the mirror answers it for that alone.

The comparison of two commits needs the right to the `contents`, which the list of a pull request's files does not; an identity without it reads that list as before.

Not built: `github.list_commits` (R-093), the reads of one issue and of issues, one commit, one run, the jobs of a run, and the controller's other poll reads, most of which GitHub answers `304`.

Amended on 2026-12-30 (#4451): the state `ci.head_checks` names for a commit is a witness and no verdict; whoever decides about the commit judges its rows.

- The state repeats the pull reader's rollup (`derive.counted_results`), which knows no App: a newer passed run hides a failed or unfinished one of its name also where another App posted it.
  Since #4560 one kind of run stands apart: a run whose App contradicts itself (the hub's ID or slug beside another one) or names no ID neither hides another run nor is hidden (`agent_hub.dfx_app.display.unproven`, `derive.apart`).
  Since #4628 that holds also for a run that names no App at all, and a run whose proof changes moves to the row it then belongs to.
- The rows name every run of the commit whose delivery the mirror stored, the hidden one too, and leave out older displays alone.
  For a head, the build of the facts (`agent_hub.automerge.mirrored`, `agent_hub.automerge.heldchecks`) and the session's read (`agent_hub.ghmirror.sessionchecks`) compare the state and the counts with the reader's and then judge the rows, so such a run still holds a merge.
  For GitHub's merge commit the reader stores no state: `Mirrored.merge_of` compares the rows with the hub's own rows (`hub.core_check`) and relies on the delivery ledger.
- A run whose delivery was lost is in no row, and a newer pass of its name hides it in the reader's state and counts too, so only the ledger shows the loss.
  Until this amendment the build of the facts did not ask for it at the head; now it reads the head's checks at GitHub once a delivery of checks was given up (`losses.lost`), as the other two did.
  It looks from three days before the oldest stored row on, or before the opening where that is older, since the lost run may be older than every row; it asks also where the ledger proves the whole life of the pull request, which says nothing of the time before.
  Every stored row counts for that time, also a status a newer one replaced and a display (`ci.HeadChecks.since`, corrected by #4477), and every attempt of a workflow run, one without a creation time with its last change (corrected by #4514).
- The build then judges the mirror's rows of the check runs and statuses beside GitHub's lists of them (`hubfacts.check_lists`, `Mirrored.beside`), because those lists are read by other rules (next point).
  So in those two lists a row that holds the head still holds it, and the same trusted configuration leaves out the runs of ignored workflows in both, such as the canceller's skipped run on every head of a branch.
  Only a check run or status the rows lack altogether can turn up there as passed.
- Every other read of the head is answered by GitHub alone after such a loss: its workflow runs, and the check runs a rule asks for by name with all their attempts (`filter=all`).
  A workflow run the mirror still holds as running therefore holds the head no more once GitHub lists it as successful.
- An ordinary head costs 5 counted requests more after a loss where the ledger had proven its workflow runs, and 2 more where it had not, since those were asked at GitHub already (`test_the_requests_of_a_build_after_a_loss`).
  A loss since the opening of a pull request also takes the proof of its comments, reviews, timeline and merge commit, as before this amendment; then a build costs 11 more than one the ledger had proven whole.
- A Ready that follows such a loss builds the facts anew in place of carrying the draft's.
  `hubfacts._carry` asks the ledger itself (`mirrored.doubtful`, #4477), before GitHub is asked and again right before the facts are kept ([ADR-3487](3487-a-finished-pull-request-is-decided-at-once.md)).
  The build that follows reads the head's checks at GitHub, also where its mirror was loaded before the ledger found the loss (`Mirrored.doubt`).
  Until #4477 only a loaded mirror named the loss, so the draft's facts were kept over it while any gap was open, while the ledger was behind, or while the rows of the head were not certain.
- A stricter state in the mirror was built and dropped: it closes nothing for these consumers, and wherever it differs from the reader's they ask GitHub's lists instead.
  Those are read by other rules: a run with the slug `dfx-agent` and no ID counts in the mirror's rows and is left out as a display there, so a failure would have become a success.
  The run that stands apart (#4560) does make the two differ, so there the build judges the mirror's rows beside GitHub's lists, as after a loss.
- Tests of the whole build and of the session's read hold the property, for the head and the merge commit, with the mirror as the source.

Older gaps, not changed by it:

- The build does not see a lost and hidden run before the ledger looked for it, on a head that carries the hub's own entry of the light checks.
  Without an entry it asks GitHub, but only until the ledger proves the head's workflow runs; from then on the mirror answers there as well.
  The ledger proves a commit only 65 seconds after its newest delivery and compares about every 30 seconds, so a proof would send every build right after a check ended to GitHub and take back what [ADR-2939](2939-the-facts-of-a-merge-are-built-by-the-event.md) saved.
  GitHub's own word `unstable` does not show it there, since the open entry explains that word.
- Nor does it look for one lost more than three days before both the opening and the oldest row of the head; no delivery says since when a commit exists.
- A refusal with `403` (`owner`) is no loss for `losses.lost`, also where GitHub names this repository or none.
- The hub, the device and the coordinator tell a display by the App's ID alone in some places and by its slug alone in others, and a status in one of the hub's two names is left out whoever posted it.
  Since #4535 a check run is no display where it or its check suite also names another ID or slug.
  Two readers cannot see such a contradiction, since they ask GitHub only for the ID of the check suite's App: the pull reader (`agent_hub.pulls.graphql`) and the runner's query of a pull request (`agent_runner.github.pullquery`).
- The reader's rollup itself knows no App; it would need the App stored in `hub.core_check`, so a migration.

Amended on 2026-12-31 (#4715): a lost delivery no longer leaves its gap open until it expires, and an open gap holds only what it concerns.

What was wrong, measured in production on 2026-12-31:

- 71 gaps of the App's webhook were open with the reason `failed`, all their five redeliveries asked, for five repositories the hub does not read.
  GitHub's first try had met a hub that was away (`502` or `500`); each redelivery then reached the route, which refused the owner with `403`.
  A first answer `403` was settled at once, 13,657 times for the same repositories, but the comparison never looked at a later attempt of a gap it already had.
- Each of them stopped the mirror for every pull request of the hub ([ADR-2939](2939-the-facts-of-a-merge-are-built-by-the-event.md)).
- Of the other 433 `failed` gaps 429 closed with the first redelivery and 4 with the second, so the redelivery itself works.

What holds since:

1. **A refusal for good settles an open gap.**
   Where a later attempt in GitHub's list shows `400`, `403` or `413`, the gap closes `settled` with that reason, in the transaction that compares the page (`store.settle_listed`).
   The hook's open counts move by the reason the gap had while it was open.
2. **After the last redelivery the hub reads the delivery itself.**
   15 minutes after a gap's fifth ask the job reads it with its content, `GET /app/hook/deliveries/{delivery_id}`, and closes the gap by what it finds (`agent_hub.deliveryledger.contents`):
   - `stored`: the delivery passed the checks of the webhook route and was stored the way the route stores it, or the hub held it already;
   - `settled`: the route would refuse it for its size, its headers or its owner;
   - `expired`: GitHub says it has the delivery no more (`404`, `410`, or a well-formed answer without a payload), or the answer or its headers name another delivery or event than the gap's.
     The pull reader then reads the repository the gap names once more as a whole, and the gap counts as lost for good, as before.

   The checks are one piece of code for both ways (`agent_hub.webhooks.intake`): size, headers and event, body, owner or installation, replay guard.
3. **Open gaps from before close the same way.**
   A gap whose asks an earlier version spent is made due for the read (`askstore.arm_spent`), and those with a proven hook (below) close by the read of their content, 4 a pass, without anybody's work.
   In production the App's webhook is signed with an `owner` hook's secret and these deliveries name other owners, so the check refuses them as the route did and the gaps close `settled` with the reason `owner`.
   The evidence for that hook is kept since #4715 only, so an older gap has it where the first walks still reach accepted deliveries on both sides of it.
   The others expire within GitHub's three days and hold only their own repository meanwhile.
   A process looks for such gaps only until a pass found fewer than a full batch.
4. **What proves such a delivery.**
   No signature is checked, since GitHub answers the payload as parsed JSON and not as the bytes it signed.
   The proof is GitHub's own answer over TLS to a request signed with the App's private key, for an attempt GitHub listed for that App's webhook, whose delivery ID must be the gap's.
   The stored body is that JSON written anew, and its stored headers leave the signatures out, so such a row is recognisable.
5. **The bounds are those of the redelivery.**
   A read counts in the same 4 a pass and 240 an hour per App (`hub.gh_redelivery_budget`), before its request, and under the same hold, deadline, budget floor and lease; it runs in the ledger's job only, while `github_delivery_redelivery` is on.
   Without an answer, or with one that cannot be read, the gap is due again after an hour, until GitHub's three days end.
   A read that never left is taken back like an ask: the gap is due again at once, and the hour keeps the count.
6. **An open gap holds its repository.**
   GitHub's list names the repository of a delivery and neither its pull request nor its commit, so the repository is the closest there is.
   A gap that names none holds every repository, and so does a webhook with more than 2,000 open gaps, one not compared in time or one with an import due.

A lost delivery is judged only by the hook of the hub whose signing held when GitHub sent it, and GitHub's own list of the App's webhook gives the evidence:

- That is the hook, of either kind and while it is active, that verified accepted deliveries both before and after the lost one, with none of another hook between them (`deliveryledger.signing`).
  Accepted is a delivery GitHub's list names `2XX` and the hub holds with a verified signature; before and after go by GitHub's time, and one of the same second proves neither.
- Evidence on one side is no proof: the secret may have moved to another active hook since, and the hook of before would refuse a delivery of the new hook's owner for good and hide its loss.
- The rule is an inference, bounded by the evidence on both sides: a secret that moved away and back between two deliveries of one hook, with none accepted in between, would not show.
  Trust in the content itself still comes from GitHub's authenticated answer over TLS (point 4).
- The content is then judged as a delivery posted with that hook's secret: an `owner` hook speaks for its own owner, an `app` hook for a bound installation.
- The delivery ID comes from GitHub's answer to the App's JWT, not from anything posted, and the stored row names the hook whose secret verified it.
  Without that secret nobody stores a row under an ID of the list: GitHub's IDs are random, and a row stored under one before GitHub delivers it would have GitHub's own try answered `409`, which proves nothing.
- No header of a request is trusted.
  `X-GitHub-Hook-ID` lies outside the signature, so the holder of another hook's secret could name the App's webhook there and have a lost delivery refused for that hook's owner, which would hide the loss.
- A row taken in by a read of its content proves no hook, since no signature verified it.
  Neither does a row that arrived more than 60 seconds from GitHub's time of the accepted attempt: another attempt brought it.
- The evidence is a list of runs on the ledger's row of the webhook (`gh_hook_health.signing`, migration `20261231181500_github_hook_signing`): a hook with the times of the first and the last delivery it verified in a row, at most 50 of GitHub's three days.
  The comparison writes it with each page, and the reads run only after a walk ended, so every hub process and every restart judges alike.
- Without that proof the outcome is `no_hook`: no request is sent or counted against a bound, and nothing is taken in or settled.
  The gap stays open and is looked at again an hour later, so evidence that comes later still lets it be read; else it expires after GitHub's three days and counts as lost.
  The pull reader reads the repository the gap names once more, once a gap and process, and the redeliveries of the other gaps go on.
- A gap that closes `settled` with the reason `owner` leaves the readers that filter this reason out (`ghmirror/losses.py`), which is intended, because the hub does not read that repository.
  `hub.core_default_since` counts a gap of every reason since `20261230180000_core_default_gap_any_reason`, so there it still counts for its own repository.
- A delivery taken in by a read of its content no longer moves `accepted_at` when GitHub lists it accepted: another receiver answered it, which proves nothing of this hub's secret.

Amended on 2027-01-01 (#4959), after the second review of #4715, in two points.

- A refusal for the owner settles only what the hub does not read.
  An open gap whose later attempt or whose content is refused with `403` closes `settled` with the reason `owner` only where it names a repository and the mirror holds no row of that one (`hub.gh_repo`, `store.OURS`).
  Where the mirror holds that repository a delivery of it was stored before, so the hub reads it and the refusal came from a binding that was missing then or from a hook that did not speak for it.
  Where GitHub's list named no repository nobody knows whose the delivery is; the hub takes the repository from that list and nothing proves that a delivery of a check always names one.
  Such a gap closes `expired` with the reason it had while open, counts as lost for every reader, one without a repository for every repository, and after the read of its content the pull reader reads the repository it names once more.
  The case without a repository came with #4976; #4959 still settled it as `owner`.
  Before, it took the reason `owner`, which the readers of `ghmirror/losses.py` leave out, so a lost failed check could hide behind a newer pass of its name.
  A gap listed with `403` on its first attempt was still settled at once as `owner`, whatever repository it named; #5099 closed that case too (below).
- A gap closes when its delivery is stored, and the projector writes what it says only afterwards.
  A build that waited for the projector through the deliveries stored when it began therefore also waits for a stored delivery a gap of its repository, or of no named one, was listed for (`mirrored.ARRIVING`), at most `hubfacts.PROJECTED_S`, and asks GitHub after that.
  Before, such a build found the gap closed and answered the lists of an unchanged head from the mirror without the delivery that had just arrived.
  The statement reads at most 200 stored deliveries after the projector's position by the primary key and probes the gaps' unique index once per webhook for each.

Amended on 2027-01-01 (#5099): a delivery first seen as refused for its owner.

- A delivery GitHub lists with `403` the first time a walk sees it was closed at once as `settled` with the reason `owner`, also where the mirror holds its repository.
  It now closes like the two later cases: where the mirror holds the repository, or GitHub's list named none (`store.OURS`), the gap closes at once as `expired` with the reason `failed`, the reason a delivery the route did not take has while it is lost.
  Every reader of losses counts it then, one without a repository for every repository; the answer `403` stays in `http_status`.
  It was never open: it moves no open count, is no missing delivery of a walk, is never asked for again, and no repository is read again for it.
- A delivery that carries no result settles as `owner` as before: a `workflow_job`, which nothing of the hub reads (`store.UNREAD`), and a `check_suite` with the action `requested` or `rerequested`, by which GitHub asks an App to run its checks (`store.ASKED`).
  GitHub's list names the event and the action of each delivery, so the ledger tells them apart without its content; an event or an action the list does not name exempts nothing.
  #5099 settled every `check_suite`; #5178 narrowed it, because a `check_suite` `completed` carries a conclusion that the hand-off of the pull requests reads (`pulls/handoff.py`): refused at first sight it is closed as a loss like every other event.
  No reader of losses asks the ledger for `check_suite` or `workflow_job`, so that row counts for none of them and only says what was lost.
- Why the App's webhook gets these refusals: by GitHub's documentation an App with write access to Checks is subscribed to `check_suite` by itself, and only an App receives its actions `requested` and `rerequested`; the webhook of an organization or a repository receives `completed` alone.
  So GitHub sends one to the App's webhook for every push to every repository of every installation of the App, whatever else the App subscribed to.
  The route refuses it in its step 4: a hook checked as an `owner` hook speaks for its own owner alone (`owner`), and an `app` hook refuses an installation nobody bound (`installation`); both answer `403`.
  The mirror holds such a repository all the same, through the deliveries of another hook.
  Which of the two refusals production gives was not read: only the hub's own counts of refusals by reason say it.
- A repository that is named but not yet held by the mirror still settles as `owner`; this change does not touch that case.
- No row closed before changes, and the build proof reads as before: it counted a closed gap of its events whatever its reason (`mirrored.LOST`).

The migration `20261231101500_github_delivery_gap_reason` lets the hub's writer update the column `reason` too; without it no open gap could take the reason of a later refusal.
The webhook of an organization has the same endpoint, `GET /orgs/{org}/hooks/{hook_id}/deliveries/{delivery_id}`, but the hub holds no credential for it (O-3), so it is left out, as its list and its redelivery are.
O-10 stays open: a delivery above the size bound is still refused, also from GitHub's record.

## 10. Open decisions of the owner

Amended on 2026-12-23: O-2 and O-3 are decided, both as recommended.
The other decisions of this list stay open, and each keeps the state the plan's section 10 names until it is decided.

- O-1: stretch the anchor reconciliation from 60 to 900 seconds for a healthy owner after seven clean days (recommended), or keep 60 seconds.
- O-2: keep the facts of every repository of a hooked owner in the clear in the mirror (recommended), or only those of the core and overview repositories.
  Decided: yes, for every repository whose deliveries the hub stores, readable by every member of the platform organization the GitHub owner is mapped to.
  A precondition of the build stays: nothing is served from the mirror before S3b binds each row to the owner whose hook may speak for it (the plan's section 8, S3).
- O-3: give the App the organization permissions the events and the list of an organization webhook need, among them "Webhooks" at write, and let the hub's own executor send the redelivery (recommended), or rely on the App's own webhook alone.
  It is a new exception to [E-62](../KONZEPT.md#e-62) and KM-36, as ADR-1937 section 4.7 says, and it changes the sentence of ADR-1759 that no operation asks for an organization permission.
  Decided: yes; the App "DFX Agent" gets the permissions of the plan's section 7, among them the organization permissions Members and Administration at read and Webhooks at write, and the hub's own executor sends the redelivery.
  O-3 is decided for the permissions of the App; the exception from E-62 and KM-36 which the permission "Webhooks" at write is (ADR-1937 section 7) is not granted by that and stays open until [KONZEPT E-62](../KONZEPT.md#e-62) names it; the App gets that permission only once [KONZEPT E-62](../KONZEPT.md#e-62) names it.
  Until then nothing that needs that exception is built; every capability stays behind its switch, and a replaced read is switched only after seven clean days of comparison (section 3.7).
- O-4: end the direct read of a session as the fallback once the comparison of S9 passed, as E-93 point 3 asks (recommended), or keep it as the fallback for good; for a repository outside the anchor's scope the direct read stays until the anchor is widened to it.
- O-5: retire the webhook of the reader App of ADR-1137 once the App "DFX Agent" delivers every event (recommended).
- O-6: a session under a person's account keeps its direct reads as an exception to E-93 (recommended until the mirror knows what an account may see), or such a session reads no fact at all.
- O-7: keep the texts of pull requests, comments, reviews and issues in a table of their own beside the stored deliveries (recommended), or leave every read of a text no delivery holds at GitHub.
- O-8: the four reads of section 3.6 stay direct reads of their operation as named exceptions to E-93 (recommended), or the operations that need them wait for a read of the synchronizer.
- O-9: the confirming read, the read of the waited heads and the read of a key no delivery can create are named exceptions to E-93 points 3 and 4 (recommended), or all three are dropped and the anchor at 60 seconds is the only bound.
- O-10: a delivery refused for its size is fetched from GitHub's record and stored without a signature (recommended), or it stays a gap and its repository is read instead.
- The plan's section 10 gives for each the recommendation, its reason and what changes with the other choice.

## 11. What this decision does not do

- It builds nothing and changes no behaviour.
- It removes no read before that read's comparison passed.
- It does not decide how content is transferred (checkout, bundle, push); those requests stay as they are.
- It does not change the lanes, floors or alarms of [ADR-1051](1051-github-budget-shared-across-the-executors.md); it lowers the demand they schedule.
- It does not move work between device and hub by itself: the packages P3, P8, P9, P10 and P11 of [runner-coordination-inventory.md](../runner-coordination-inventory.md) do, and this plan says what their reads become.
