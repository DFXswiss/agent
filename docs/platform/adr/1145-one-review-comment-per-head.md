# ADR-1145: One review comment of a kind per head, and the label `ci` without a second comment

Status: Accepted (2026-12-14), the owner's finding on DFXswiss/agent#1105; amends [ADR-902](902-no-ci-before-review-1.md) (what happens when the label `ci` comes after the Review 1 comment) and [ADR-983](983-label-ci-only-after-a-defect-free-review-1.md) (the platform's own Review 1 sets `ci` right before it)
Amended by [ADR-1921](1921-the-develop-merge-gate-requires-the-release-gates-light-jobs.md): the CI controller counts a head as started only when each light workflow has a run on it.
Amended by [ADR-3765](3765-the-platform-decides-who-reaches-a-repository.md) (2026-12-28): the live claim of a review is unique per repository instead of per workgroup, because several workgroups may share a repository; what counts as a repetition stays.

- [KONZEPT](../KONZEPT.md): [E-59](../KONZEPT.md#e-59)
- Deviates from DESIGN.md: no
- Summary: The platform posts a review comment of a kind (Review 1 or Review 2) once per head of a pull request; a further one of the same kind for the same head passes only with another result: another number of defects, for Review 2 also another `blocks_merge`, or as a Review 2 of another known model (addendum 2026-12-19).
  The hub refuses a repetition (`review_duplicate`) on the facts the runner reads at GitHub, and refuses when a fact is unknown or a registration names none (fail closed).
  The platform sets the label `ci` on a draft right before it posts a defect-free Review 1 comment there, and dispatches the gate of the light checks when it adds `ci` after the comment, so the comment is never repeated to start the light checks.
  Every refusal the hub decides names its reason in the runner's answer, `label_forbidden` the missing fact.

(Numbered after its pull request, `adr/README.md`.)

## Context

On DFXswiss/agent#1105 the same Review 1 of the same head (`8379f042`) was posted twice, 30 seconds apart.
The two comments differed in one line only, which said that the comment was posted a second time after the label `ci` was set, so that the gate starts the light checks of the draft.
The cause was the CI start rule of ADR-902: the gate `.github/workflows/ci-after-review-1.yml` starts the light checks of a draft only when it carries `ci` at the time of the Review 1 comment, nothing starts on GitHub when the label comes later, and the documents named a second Review 1 comment as one way out.
On DFXswiss/agent#1142 the same order problem showed: its Review 1 comment was posted before `ci` could be set (ADR-983 refuses `ci` until that comment exists), so the light checks of the draft did not start.
The owner: the hub must prevent this.

## Decision

### 1. The label `ci` after the comment starts the light checks without a second comment

The gate keeps its triggers: a `labeled` trigger would take a runner for every label set before Review 1, which ADR-902 (decision D1) rules out.
Instead the platform starts the gate itself:

- `github.update_pull_request` whose labels add `ci` to an open draft dispatches the gate (`POST /repos/{r}/actions/workflows/ci-after-review-1.yml/dispatches` with the pull request's number, on the default branch).
  The hub lets `ci` through only once a defect-free Review 1 comment names the head (ADR-983), and a dispatched gate looks for that comment among every comment of the pull request with the same parser as on a comment event.
  A repository without the gate answers `404` and gets nothing; a refused dispatch is logged and leaves the labels as they are.
  The App asks for `actions: write` for such an update.
- After a person set `ci` on GitHub, the platform's CI controller starts the gate: it already polls the open pull requests, and for a pull request whose light checks may start (no draft, or a draft with `ci`) and whose current head has a Review 1 comment the A38 guard counts, it dispatches the gate on the pull request's base branch once per pull request and head (kept in its ledger).
  It dispatches nothing when a light workflow (`platform-pr-check`, `platform-static`) has a run on the head already, because then the gate started them; a heavy suite a person started does not count.
  Changed by [ADR-1921](1921-the-develop-merge-gate-requires-the-release-gates-light-jobs.md) decision 7: it dispatches nothing only when each light workflow the repository has has a run on the head.
  It dispatches only when the comment's own gate cannot have started them: the label `ci` came after the Review 1 comment, or the gate's own run of that comment has ended without a dispatch.
  Changed by [ADR-1921](1921-the-develop-merge-gate-requires-the-release-gates-light-jobs.md) decision 7: or that run ended without dispatching each light workflow; a gate run that fails after dispatching only some of them is started once more for that head.
  Only a comment of the first review run is the Review 1 comment: a defect-free Review 2 of the head is never taken for it.
  The gate names each run after its pull request and comment (`run-name`: `gate pr <n> comment <id>`), because a run of the comment event carries no pull request and every comment of the repository starts one; the controller pages the gate's runs created within ten minutes of the comment until it finds that run (`GATE_RUN_CREATED_S`).
  GitHub creates that run within seconds, and no number of later comment runs hides it from that window.
  While that window is open and the run is not listed nothing is due; a run not listed once the window has passed - one GitHub never created, or one named before the gate's `run-name` - never comes, and the controller dispatches the gate once for the head.
  This also covers a Review 1 comment whose spaced JSON the gate's job condition skipped.
  The installation tokens of the platform App are not narrowed; where the installation does not grant Actions, GitHub refuses the start and the controller logs it and asks again on a later poll.

### 2. The platform's own Review 1 comes after the label

`github.comment` with a defect-free first-run review the A38 guard counts whose machine block names the pull request's current head, on an open draft without `ci`, adds `ci` (`POST /repos/{r}/issues/{n}/labels`) right before it posts the comment.
The label is set only after the A38 guard check of that very comment passed (`github.a38.check`: the guard's own parser, the current head, the pull request's author, the pass lanes with the provider, model and model number of the review session's model), so `ci` still comes only with a defect-free Review 1 of the current head, as ADR-983 intends.
A guard refusal posts neither the label nor the comment.
A refusal of the label fails the operation and posts nothing, since the order would be wrong again.
Amended 2026-12-22 (production incident: authors with the role read in the repository could not post a Review 1 at all, #1920, #1924, #1925, #1952, #2010):
the label `ci` of a Review 1 and its removal are written by the company App `dfx-agent` (`labeller`), the comment by the author's account, in that order;
no company App for the owner on the device fails visibly and posts nothing.
The App is only one whose company record the operation may act with by the identity rules (`identity.usable_in`, `identity.opens`): the task's own organization's, enabled for the workgroup with the task owner an active member, or the operator's where those rules allow it, its author not revoked;
another organization's App on the same device never writes, also when its installation names the owner (`not_this_organization`).
Where the session's account may not label (no triage, push, maintain or admin, as the pre-check read it), `github.update_pull_request` has the App write exactly the requested label difference to the labels its first `GET` of the pull request already read (no further read), label by label:
`POST .../labels {labels: [name]}` for each added label, `DELETE .../labels/{name}` for each removed one, never a replacement of the whole set.
An added `ci` is written last, after every other write succeeded, so a refusal partway never leaves `ci` without the gate's dispatch; the earlier writes stay, and the refusal names them and the writes not done (`; already written: +bug; not written: -old, +ci.`).
`ci` keeps its rules: the hub refuses it before a defect-free Review 1 (`label_forbidden`, ADR-983), and only a newly added `ci` widens the App's scope by `actions` write (`app.GATE`) and sends the gate's dispatch.
An account that may label writes its labels itself as before.
A refused step names itself, its label, its writer, the request and GitHub's status (`Label <name> refused by <writer>: <request> answered HTTP 403 (forbidden): <message>`).
This is the one exception to ADR-983's rule that only a person sets `ci` before the comment exists: the comment the guard counts is posted in the same operation.

### 3. One review comment of a kind per head

A review comment is an A38 review record: the guard's marker anywhere in the text, or `a38_review: true`.
Its kind is `first` or `second`: the lanes of the second review run make a second run, as the guard's `check_comment` reads them.
Its result is the integer `defects` of its machine block, for Review 2 together with its boolean `blocks_merge` (null when the block names none).
A newer Review 2 with `blocks_merge` false clears an older blocking Review 2 of the same head (`docs/a38.md`, section "Review completion"), also with the same `defects`, so it is no repetition; the `blocks_merge` of a Review 1 is no part of its result.
The hub refuses a review comment (check H3b of the registration, `agent_hub.operations.reviews`) with `review_duplicate` when the pull request already holds a review comment of the same kind for the head the new review names whose result is the same or whose `defects` are unknown.
The head is the one the review's machine block names, else the pull request's current head: the guard counts a Review 1 of an ancestor after markdown-only commits, so such a review is held and claimed under the head it names, never under the newer current head.
A new review of the same kind passes only for a new head, or when every review of that kind for the head names another result.
Only the comments of the pull request's author count as held reviews, because only they count for the guard.

The hub never sees the parameters and does not read GitHub, so the runner's pre-check reads the facts and names them in plaintext in the registration (`review_once`: `review`, `run`, `head`, `defects`, `blocks_merge`, `posted`), as ADR-983 does for the label.
A fact the runner cannot read stays `null`, and the hub refuses (fail closed).
A `github.comment` or `web.request` registered without `review_once` is refused with `params_invalid`, a code every runner knows.
Two registrations close together both read no posted review, so the hub also keeps one live row of the new table `hub.review_claim` per workgroup, pull request, head, kind and result, written in the registration's transaction when it accepts the operation (unique index `review_claim_live`, a null `blocks_merge` equal to another).
The registration names the pull request as the device names a link of one (`pull`: the link tag of repository and number under the workgroup key); the hub reads neither.
A second operation for a held row is refused with `review_duplicate` while the first one is pending, executing or succeeded; when the first one fails or expires its row is released, never deleted.
A review comment whose machine block the guard's parser does not read, or that names no non-negative integer of defects, is refused in the runner's pre-check with `params_invalid` and the guard's reason, never with `review_duplicate`.
A `web.request` is decoded as the label facts of ADR-983 decode a request - percent and form encodings, JSON at any depth with JSON inside strings and GraphQL variables, the query string -; one that carries the review marker in any of them, or that does not decode to the end, is a review whose other facts are unknown, so it is refused.
So is a write (`POST`, `PUT`, `PATCH`) to a path that names GraphQL on a GitHub API host whose texts name the word `mutation` and a comment (`addComment`, `updateIssueComment`, ...), since its strings may write the marker in GraphQL escapes.
A GitHub API host is `api.github.com` or the host of the GitHub API the runner's own client is configured for (`GITHUB_API_URL`); a write whose URL names no host that can be read counts as well (fail closed).
Other requests that only mention a mutation and a comment - a chat message, a search, a GraphQL query, a comment mutation of another service such as Linear's `commentCreate` - are no review, because only a comment on GitHub reaches the A38 guard.
A comment whose post fails after the executor added `ci` takes the label back (`DELETE …/labels/ci`) and logs it.
The platform has no operation that edits a comment.
The runner names the existing comment in the message of the refusal; a guest without this change gets `params_invalid` with the same message.

### 4. Every refusal names its reason

On DFXswiss/agent#1128 at 12:43Z the label `ci` was refused although a defect-free Review 1 comment existed.
That comment named head `da53a7d7`; the current head was `7edd75a3`, a markdown-only commit after it, which the Review 2 comment named.
The facts of the label count only a Review 1 comment that names the current head, as the gate `ci-after-review-1.yml` does, which would have started nothing for the label either; so the hub refused it with `label_forbidden`, as ADR-983 says.
The task saw a bare `params_invalid` without a sentence: the hub answers a refusal with its code only, the runner added no sentence, and a guest without the change `ADR-983` gets `label_forbidden` named `params_invalid`.
So the runner now names the reason of every refusal the hub decides.
For `label_forbidden` it names the missing fact from the facts it read: the current head and the heads the defect-free Review 1 comments name, or that a defect-free Review 1 comment names the current head but its poster has no write access to the repository, or which read failed, or that an issue or a web request never gets `ci`.
For `review_duplicate` it names the existing comment, and for every other code the reason of the code; a guest without the change keeps the sentence under the older code.
A Review 1 comment of the current head - which the platform posts with the label set right before it on a draft (section 2) - lets `ci` through.

## Consequences

- The incident of #1105 is refused: the second Review 1 of `8379f042` with `defects` 0 next to the first one.
- A runner older than this change, registering at a hub with this change, has every `github.comment` and `web.request` refused (`params_invalid`) until it is updated: fail closed.
- The hub migration `20261214181503_review_claims` adds the table `hub.review_claim`; the previous hub code names none of it.
- The pre-check of a review comment reads the pull request and up to ten pages of its comments.
- A review comment whose machine block names no number of defects is refused as well; the guard would not count it either.

## Addendum 2026-12-15: a runner older than this change comments as before

The production release of 2026-12-15 (about 13:10 UTC) brought the hub before the runners, as every release does.
Every `github.comment` and `web.request` of a device that still ran the runner before this change was then refused with `params_invalid`: its registration names no `review_once`, and that runner has no sentence for the code, so the task saw a bare `params_invalid` for every comment, also a plain one (the same pattern as the label incident of 2026-12-14, `agent_hub.operations.labels`).
The second consequence above held for every device until its runner was updated.

So the runner announces the feature `review.once` (`agent_hub.device.features.REVIEW_ONCE`), and the hub refuses a registration without `review_once` only from a device that announced it (fail closed for a runner that names the facts and left them out).
A device that did not announce it runs a runner older than this change, which neither sends the facts nor can be judged: its registration without them passes as it did before this change.
Facts that a device names are judged as before, whatever the device announced, and `review_duplicate` stays.
The order of the release is then free: a hub with this addendum before the runners refuses no comment of an older runner.
The runner also gives every error object of an operation a message: a message outside the contract is made conforming (every character outside printable ASCII becomes `?`, a text longer than 1024 characters is cut with `...`), and a missing one names the code, so no refusal is answered with a bare code.

## Addendum 2026-12-19: a Review 2 of another model is no repetition

DFXswiss/agent#1839 and #1841: [ADR-1153](1153-a-merge-never-waives-review-2-or-its-fixes.md) decision 3 counts a Review 2 whose pass lanes do not name the base's `review2_model` as missing.
A head that already held a Review 2 of another model with the same result then had the owed Review 2 of the policy model refused with `review_duplicate` for good, so its merge obligation could never close (at least #1439, DFXswiss/app#2279, #1569, #1639, #1550 and #1553).

So the result of a Review 2 also names its model: the `model_number` every pass lane (`result` `pass`) of its machine block names alike, else unknown.
A Review 1 names no model; its result stays its `defects` alone.
A new Review 2 is no repetition of a posted Review 2 of the same head with the same `defects` and `blocks_merge` only when both models are known and differ; an unknown model on either side keeps it a repetition (fail closed), and the same model with the same result is refused as before.
The live claim follows the same rule: `hub.review_claim` keeps the model of a Review 2 (null for Review 1 and when unknown), the unique index `review_claim_live` includes it, and the hub refuses a claim of the same result next to a live row of an unknown model, or of an unknown model next to a live row of any model, under an advisory lock of the pull request, head and kind.

The runner reads the models and names them (`model` in `review_once` and in each posted review) only to a hub with `limits.api` 7; towards an older hub it sends exactly what it sent before, and its message of the refusal follows the rule of the hub it was sent to.
A hub of `limits.api` 7 takes a registration without `model` as before (unknown model: a repetition), so hub and runners may be released in either order.
The hub migration `20261219191839_review_claim_model` adds the column and re-creates the index; existing rows keep a null model.

A succeeded operation's claim is never released, and no row written before this migration names a model.
A null model alone would therefore keep refusing the owed Review 2 on every head whose Review 2 of another model was posted before this release, and on every head whose Review 2 an older runner registers while the hub is already new.
So the migration also adds `model_read` (not null, default false): true when the registration named the key `model`, so that a null model means the lanes named none alike; false for every existing row and for a registration without the key, whose model was never recorded.
A live row with `model_read` true keeps the rule above (null holds every model, a known model holds the same model).
A live row with `model_read` false holds every model while its operation is not `succeeded` (a race of two registrations), and always holds a review of an unknown model; it no longer holds a Review 2 of a known model once its operation succeeded at least fifteen minutes ago (`agent_hub.operations.reviews.SETTLED`).
Its comment is on GitHub then: the registering runner reads it with its model among the posted reviews, which decide as above, fail closed.
The fifteen minutes cover a registration whose runner read the comments just before that comment was posted and sends it late: a runner sends the body built from its pre-check facts for up to 600 seconds (`agent_runner.operations.pipeline.EXPIRY_S`, also after retries and a restart), and a test keeps `SETTLED` above that bound.
The previous hub code names the old index's columns in its `ON CONFLICT`, which no index matches any more: on this schema it would answer every registration of a review comment with an error, so the hub is not rolled back past this release.
