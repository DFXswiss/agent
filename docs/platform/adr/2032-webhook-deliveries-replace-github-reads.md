# ADR-2032: The stored webhook deliveries replace the reads at GitHub

Status: Proposed (2026-12-22); the decision of step 2 of rule [E-94](../KONZEPT.md#e-94) and the inventory that rule [E-93](../KONZEPT.md#e-93) asks for.
It changes no code, no runtime behaviour, no permission and no secret by itself; the implementation follows in the work packages of section 9.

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
| The hub, the CLI of the platform and the legacy hub | H-01 to H-96 | [hub.md](../github-request-inventory/hub.md) |
| The runner's client and its session operations | R-001 and following | [runner-operations.md](../github-request-inventory/runner-operations.md) |
| The runner's background work and the CI controller | B-001 and following | [runner-background.md](../github-request-inventory/runner-background.md) |
| Every other component | X-001 and following | [other-components.md](../github-request-inventory/other-components.md) |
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
- The tables of ADR-1137 (`hub.core_*`) become views of the mirror's rows for the listed repositories in the last package; until then both exist and are compared.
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

### 3.4 Completeness is proven on the list of deliveries, not fact by fact

- GitHub keeps for every hook the list of its deliveries with the delivery ID, the event, the action, the repository and the answer it got.
- The hub compares that list with its stored rows every 30 seconds per hook and asks GitHub to send again every delivery it does not hold (W3 of ADR-1937, pulled forward and run far more often than its once a day).
- One cheap request per hook thus proves for every fact at once that nothing was lost, where today each consumer proves it for itself with its own poll.
- A delivery GitHub cannot send again, or one above the body limit, names its repository in the list, and the synchronizer reads that repository's state instead.

### 3.5 Every fact knows whether it is current

- Every row of the mirror carries the delivery that wrote it, GitHub's own time of the fact and the time of the write.
- Every owner and hook carries its state of health: the time through which the list of deliveries was compared, the projector's lag, the lag of the newest deliveries and the missing echoes of the platform's own writes.
- A fact is current when its hooks are healthy, the projector has no lag and the row carries no reason.
- A fact that is not current carries its reason in the database, as E-93 point 4 asks, and the synchronizer reads it; nothing else does.
- While an owner is not healthy, the synchronizer reads that owner's repositories at today's intervals, so the quality is today's in every state the hub can detect.

### 3.6 Reads that remain are asked once, by key or by event

- A fact GitHub computes on demand is read when a delivery says its inputs changed, never on a timer: the merge state of a pull request after a `push` to its head or to its base, once per pair of head and base commit.
- A fact of an immutable key is read once and kept: the files of a pull request per head and base, a comparison per pair of commits, a commit's parents and verification, the annotations of a finished check run.
- A file the rules read at a branch's head is read again only when a `push` to that branch names its path, and the hub keeps the parsed result, never the file ([E-67](../KONZEPT.md#e-67)).
- A fact that events report only in part is kept until an event that can change it arrives: the permission of a collaborator, the rules of a branch, the repositories of an installation.

### 3.7 Compare first, remove afterwards

- Every replaced read first runs in comparison: the read still goes out as today, its answer is compared with the mirror's, and every difference is counted by cause and shown.
- The mirror's answer is used for nothing before its comparison passed.
- A read is switched to the mirror after seven consecutive days without an unexplained difference, and its code is removed one release later.
- The comparison is a new capability and stands behind the feature switch of its package; a defect it finds in today's code is fixed without a switch.

### 3.8 Texts stay in the delivery; the model points at them

- The mirror keeps facts: identities, states, names, times, counts, commit IDs and paths.
- A text (the body of a pull request, a comment, a review) stays only in the stored delivery; the mirror keeps the `seq` of the delivery that holds the newest text and its digest.
- A code excerpt of a delivery (a diff hunk of a review comment) is never copied out of the stored delivery (E-67, which E-94 changed for the deliveries only).
- What the platform derives from a text at projection time is a fact and is kept: the run, the head, the defects and the model of an A38 review comment, and the declared auto-merge class of a pull request text.

### 3.9 Who reads the model and the stored bodies

- Every consumer reads the mirror through the Agent API, and the frontend reads nothing else; the routes are in the plan's section 4.
- A GitHub owner belongs to the platform organization that connected it, and the members of that organization read its facts, as ADR-1137 section 8 says for the core repositories.
- A session reads the facts of a repository when its task's organization owns the mapping and its GitHub identity is an App installation that holds the repository.
- No route serves a stored delivery as such (ADR-1937 section 4.9 stays).
- A text is served only as part of its object, through that object's route, to the readers of that object.
- That the facts of every repository of a hooked owner lie in the clear in the model, beyond the stored bodies, is open decision O-2 of section 10.

### 3.10 The limits stay

- The webhook route does not grow: it verifies, stores and answers, and the projector does everything else outside the request.
- Every Agent API call and every statement behind it stays within 100 ms on every request ([E-87](../KONZEPT.md#e-87), ADR-1191); the projector's own statements are held to the same bound.
- The projector applies one delivery per transaction with a bounded number of indexed statements and never computes over a whole table.
- The hub deletes nothing ([E-66](../KONZEPT.md#e-66)): the mirror's overwritten rows go to `hub.row_history`, and the plan's section 9 bounds their growth.

## 4. What the hub keeps

The plan's section 4 lists every table of the mirror with its source events, its key and its order rule.
In short: repositories and installations, refs and commits, pull requests with their labels, reviews, comments and threads, check suites, check runs, statuses, workflow runs and jobs, issues, releases, deployments, rules, hooks and the health of every hook.

## 5. What cannot be replaced

| Fact | Why no delivery carries it | What remains |
|---|---|---|
| Merge state of a pull request | GitHub computes it on demand and sends no event when it is known | one batched read per pair of head and base commit |
| Files of a pull request, comparisons | no payload lists them | one read per head and base, kept |
| File contents, trees, archives, bundles, pushes | content, which the hub never stores | the transfer itself |
| Parents and verification of a commit | `push` omits both | one read per commit, kept |
| Annotations and logs of a run | payloads carry a count and a link | one read per finished run, logs on request |
| Effective permission of a person | events report direct grants only | one read, kept until a membership event |
| Evaluated rules of a branch | events carry definitions, not the evaluation | one read after each rule event |
| Tokens of an installation | a token is issued, not announced | one exchange per token lifetime |
| Every write | a write is an act | the write, confirmed by its own delivery |

## 6. Correctness

The plan's section 5 names for every way a delivery goes wrong the mechanism and its test.
The rules in short:

- Twice: a delivery ID is stored once, and the same change over two hooks is applied to the same row by GitHub's own identifier, so the second application changes nothing.
- Out of order: every object has an order rule (its `updated_at`, its status rank, a ref's chain of `before` and `after`), and an older fact never overwrites a newer one.
- Never or late: the comparison of the list of deliveries finds it within 30 seconds, and the lag of the deliveries and the missing echo of an own write show a late hook.
- Not at all at GitHub: the anchor reconciliation of section 7 bounds what no list can show.
- Hub down: GitHub's list still holds what it could not deliver, and the hub asks for all of it at its start.
- Empty model: a repository is imported once with the reads of today before its facts are used.
- A new or changed event: every body is stored whole, the projector ignores what it does not know and counts it, and a later version can project the stored rows again.

## 7. The anchor reconciliation and its interval

- One read stays as the bound for what neither the list of deliveries nor any signal can show: a change for which GitHub never created a delivery.
- It is a lean comparison per repository: the open pull requests with their head, base, state and time of change, the heads of the listed branches and the rollup state of each head.
- While a package is in comparison it runs every 60 seconds, as the reconciliation of ADR-1137 does today, and is itself the measurement of the model.
- After the comparison it runs every 900 seconds for a healthy owner and every 60 seconds for an owner that is not healthy.
- A difference the anchor finds that no signal announced returns that owner to 60 seconds for 24 hours and raises an alarm.
- The justification of 900 seconds is the measurement, not an assumption: the interval is stretched only after seven days in which the anchor found nothing the signals had not already shown.
- The stretch is open decision O-1 of section 10, because it is the one place where a fault no signal shows is corrected later than today.

## 8. The saving

The plan's section 6 gives the requests per hour today and after for every item, per resource and per class, from the measured baseline of 2026-12-22 and the timers of the code.
The largest savings come first in the order of the work packages.

## 9. Work packages

Each package is one pull request with a Review 1 and a Review 2; production keeps working after each, and each can be released and rolled back alone.
The plan's section 8 gives for each its change, its tests, the measurement that confirms its saving, its comparison and the reads it finally removes.

| Package | Content |
|---|---|
| S0 | the baseline measured per call site, on the instrument of #1914 |
| S1 | the comparison of the list of deliveries every 30 seconds with redelivery (W3) and the health of every hook |
| S2 | the hook kinds and the missing events (W2), so every owner's deliveries arrive |
| S3 | the projector and the mirror's tables for pull requests, comments, reviews and labels, in comparison |
| S4 | checks, statuses, workflow runs and jobs in the mirror, in comparison |
| S5 | refs, commits, repositories and installations in the mirror, in comparison |
| S6 | the reads by key and by event of section 3.6 and their kept answers |
| S7 | the pull reader's follow-up reads and the 60-second reconciliation end |
| S8 | the merge facts, the release facts, the stages and the build heads are taken from the mirror |
| S9 | the session operations that read facts are answered from the mirror |
| S10 | waiting for checks and the CI controller's poll are driven by the mirror |
| S11 | the remaining device rounds end, and the device feed with them |
| S12 | the anchor interval is stretched, and `hub.core_*` becomes a view of the mirror |

## 10. Open decisions of the owner

- O-1: stretch the anchor reconciliation from 60 to 900 seconds for a healthy owner after seven clean days (recommended), or keep 60 seconds.
- O-2: keep the facts of every repository of a hooked owner in the clear in the mirror (recommended), or only those of the core and overview repositories.
- O-3: give the App the organization permission "Webhooks" so the hub can list and redeliver the deliveries of an organization webhook (recommended), or rely on the App's own webhook alone.
- O-4: end the direct read of a session as the fallback once the comparison passed (E-93 point 3), or keep it as the fallback.
- O-5: retire the webhook of the reader App of ADR-1137 once the App "DFX Agent" delivers every event (recommended).
- The plan's section 10 gives for each the recommendation, its reason and what changes with the other choice.

## 11. What this decision does not do

- It builds nothing and changes no behaviour.
- It removes no read before that read's comparison passed.
- It does not decide how content is transferred (checkout, bundle, push); those requests stay as they are.
- It does not change the lanes, floors or alarms of [ADR-1051](1051-github-budget-shared-across-the-executors.md); it lowers the demand they schedule.
- It does not move work between device and hub by itself: the packages P3, P8, P9, P10 and P11 of [runner-coordination-inventory.md](../runner-coordination-inventory.md) do, and this plan says what their reads become.
