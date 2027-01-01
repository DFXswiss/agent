# ADR-1298: No Ready before Review 1 and Review 2 of the head

Status: Accepted (2026-12-15, decision of the owner).
Changed by [ADR-1939](1939-the-hub-decides-and-writes-ready.md) (2026-12-21, WP-29b of ADR-1932): the hub decides
Ready from its own facts at the registration of `github.update_pull_request` and for auto-merge's Ready, and its own
writer marks the pull request ready; the runner's Ready rule (`ready_rule.check`, `need_of`, `hold_of`, `own_accounts`, the permit)
is gone, and the GitHub client refuses every Ready write of a runner.
Extends [ADR-1153](1153-a-merge-never-waives-review-2-or-its-fixes.md) (its review rule now also decides Ready) and the executor of `github.update_pull_request` (HOT-30); it weakens no rule of them.
Amended on 2026-12-26 by [ADR-2930](2930-a-review-stays-valid-when-the-head-only-takes-develop-in.md): for Ready, a review record the hub carried over to a head that only takes the base branch in counts as a review of exactly that head.
Since 2026-12-27 that holds too for a head whose own commits change nothing but CSV files ([ADR-3588](3588-csv-files-are-no-change-and-a-markdown-conflict-keeps-the-reviews.md)).
Amended on 2026-12-28 by [ADR-3726](3726-what-a-person-may-do-on-github-works-on-the-platform.md): a person may mark ready without these reviews through their own GitHub account ([amendment](#amendment-2026-12-28-a-persons-own-ready)).
Amended on 2026-12-30: `docs/a38.md`, "Which reviews Ready and a merge need", alone says which reviews Ready needs and what decides it; a value named here is the one of its date.

- [KONZEPT](../KONZEPT.md): [E-80](../KONZEPT.md#e-80)
- Deviates from DESIGN.md: no
- Summary: No path of the platform takes a pull request out of draft unless a valid Review 1 and a clean Review 2 comment of exactly its current head exist, and never on a repository whose A38 guard owns Ready.
  The pull requests of a task are always opened as drafts; only the release pull requests of the CI controller are not (decision 6).
  Outside the platform, the release automation of this repository opens `staging` -> `main` ready since 2026-12-28 (ADR-1821 section 15).
  The pre-check, the executor and the GitHub client each refuse every other Ready with `rights_denied` and `ready_rule=<code>`.

(Numbered after its pull request, `adr/README.md`.)

## Context

The owner, 2026-12-15, verbatim:

> sicherstellen, dass sowas nie wieder passiert

DFXswiss/agent#1290 was marked ready for review on 2026-12-15 at 13:20:15 UTC by the platform's App, without a Review 1 or Review 2 comment of its head `31edf9ff` and without CI.
The evidence:

- GitHub's timeline of #1290 holds the event `ready_for_review` at 13:20:15 UTC by the platform's App.
- The platform's operation `github.update_pull_request` `01a279dc-5aef-7b8c-8d3e-cf566463a5dc` ran from 13:20:14 to 13:20:18 UTC in session `01a2780c-04c7-72b6-9d67-38b35198f0c0` of task `01a26cb3-b4ef-7712-9c0e-1a38d5b63ba2`.
- The hub's audit holds `pr.involved` with the role `updated` at 13:20:26 UTC on the link of the pull request, which was `draft: true` at 13:20:12 UTC.
- The same session marked DFXswiss/agent#1248 ready at 13:16:12 UTC (operation `github.update_pull_request` `01a279d8-abc3-7574-97d1-eac6641fc649`, `draft: false`).

It was no single case.
Across the organization DFXswiss on 2026-12-15, the platform's App marked pull requests ready 60 times:

- 28 of them without a first-review comment at the head, among them agent#1252, #1117, #1257, #1070, #1264, #1256, #1076, #1269, #1167, #1215, #1275, #1278, #1248, #1290, #1282; app#2025, #2037, #2046, #2051, #1955, #2071; wallet-api#160, #191; and four pull requests of a private repository of the organization.
- 2 of them without a second review: pricing-proxy#20, wallet-api#160.

The rule therefore applies to every repository the platform writes to, also one the approval policy does not serve (decision 1).

Why it passed:

- The executor of `github.update_pull_request` sent the GraphQL mutation `markPullRequestReadyForReview` for `draft: false` with no check at all (`src/agent_runner/github/pull_update.py`).
- Its pre-check, the comment gate (`text_gate.checked`), judges only the text and explicitly not an update of the draft state alone.
- The hub has no rule on the draft state either; auto-merge only waits while a pull request is a draft and never marks one ready.
- [KONZEPT E-80](../KONZEPT.md#e-80) point 3 and `docs/a38.md` said that a session never takes Ready itself, but nothing of the platform enforced it.

## Decision

1. **The Ready rule** (`agent_runner.github.ready_rule`).
   No path of the platform takes a pull request out of draft unless, at exactly its current head, a valid Review 1 comment and a valid Review 2 comment exist, as `docs/a38.md` defines them: Review 2 with `defects` 0, and where the approval policy's base names `review2_model`, that model on every pass lane.
   The comments are read with the merge's own rule (`review_rule.facts` and `review_rule.code`, the A38 guard's selection and parser), never a second parser.
   A Review 2 the guard carries over a head that only merged the base ([ADR-1193](1193-reduced-review-of-merge-only-and-markdown-only-heads.md)) does not count here: such a head needs both reviews of exactly it, as for a merge.
   The rule judges every repository and base: where the approval policy serves neither, "no rule" never means "allowed", and both reviews are needed without a model (fail closed).
   `one_review_authors` of the trusted `.github/pr-guard.json` waives no Review 2 here either, as ADR-1153 decided for a merge.
   Every fact that does not read refuses.
2. **The guard owns Ready where it says so.**
   On a repository whose trusted `.github/pr-guard.json` on the default branch's tip has `lifecycle.enabled` and `lifecycle.auto_ready` true (read as auto-merge and the light-check rule read it), the platform never marks a pull request ready, also with both reviews: the A38 guard does, or a person.
   Withdrawn by [ADR-1905](1905-an-authorized-agent-marks-ready-and-asks-the-hub-to-merge.md) (the owner's decision of 2026-12-21): who asks is no condition; the reviews of the head below are the rule, and `guard_owns_ready` and `guard_unreadable` are gone.
   A trusted file out of the guard's form refuses as `guard_unreadable`.
3. **Refusals: `rights_denied` with `ready_rule=<code>`, no new error code.**
   The codes, the first that holds: `guard_owns_ready`, `guard_unreadable`, `review_unreadable`, `review1_missing`, `review_head_mismatch`, `review2_missing`, `review2_defects`, `review2_model`; and `new_pull_not_draft` (point 4) and `ready_not_permitted` (point 6).
   A new error code would break the runners and guests that do not know it yet (the incident named in `agent_hub/operations/labels.py`), so the code stays `rights_denied` and the prefix names the rule, as `review_rule=` and `checks_rule=` of ADR-1153 do.
4. **A new pull request is a draft.**
   `github.create_pull_request` whose effective `draft` is not true - also through the workgroup's `pr_draft_default` false - is refused with `new_pull_not_draft`: the head of a new pull request carries no review comment yet.
5. **The pre-check and the executor.**
   The pre-check of `github.update_pull_request` (`text_gate.ready_checked`) runs the rule for `draft: false` on a pull request that is a draft now and refuses with the pointer `/params/draft`: a local rejection, which the hub records as `operation.rejected` with its code in the task's operations and in its audit.
   The executor runs the rule once more right before the mutation (`pull_update.ready`), because the head may move between the pre-check and the executor; its refusal is `operation.failed` with `rights_denied`, and the runner writes the log line `runner.github ready_refused operation_id=… pr=… code=…`, since `operation.failed` keeps no message.
6. **The GitHub client is the chokepoint** (`agent_runner.github.ready_shapes`, `client.ReadyRefused`).
   The client refuses, before anything is sent, every write whose body is a GraphQL query that names `markPullRequestReadyForReview` (in any case, with any whitespace inside, under an alias or beside other mutations), every REST create of a pull request that does not ask for `draft: true` and every REST update of a pull request with `draft` other than true.
   A path of pull requests is one whose reading - as sent or after any decoding of its percent escapes, as `label_names` reads a label path, without query, normalised - is as a whole a route of pull requests.
   Those routes are `/repos/{o}/{r}/pulls[/{n}]` and `/repositories/{id}/pulls[/{n}]` (where GitHub redirects a renamed repository), in any case, with the prefix `/api/v3` or none, any repeated slash, dot segment or trailing slash.
   Any write to the list is a create, any write to `/pulls/{n}` an update, and a path still escaped after the decoding rounds counts as a create (fail closed); a branch, file, label or subresource whose path only ends in `pulls` is no path of pull requests.
   Only `/repos/{o}/{r}/pulls/{n}` can be named by a permit; the form by the repository's ID never.
   The query string of every write - of its path or URL and its `params` - is judged too, in every decoded reading and as its keys and values (`ready_shapes.query_refusal`, the one function the client and `web.request` share): a text that names either mutation refuses, and so does `draft` other than `true` on a path of pull requests.
   The platform opens pull requests over REST only.
   So every GraphQL write whose query text contains `createPullRequest` or `revertPullRequest` (which opens a pull request reverting a merged one, as GitHub opens it, not as a draft) anywhere is refused: in any case, also in a comment, a string or a type name, also in a batch and also when it asks for a draft.
   Such a write is never permitted, not even by the release permit.
   These names and `markPullRequestReadyForReview` are found as substrings of the raw query text, comments included.
   A deny list of names misses the next mutation that opens or readies a pull request (Review 2 found `revertPullRequest` after `createPullRequest`), so the client sends a GraphQL mutation only from an allowlist of the mutations the runner itself sends (`ready_shapes.ALLOWED_MUTATIONS`, `ready_shapes.mutation_refusal`).
   They are `convertPullRequestToDraft` (`TO_DRAFT`, `src/agent_runner/github/pull_update.py:47`) and `markPullRequestReadyForReview` (`TO_READY`, `src/agent_runner/github/pull_update.py:48`), the latter only under the Ready rule's permit.
   Amended with #3066: `updateRefs` is on the list as well (`MOVE`, `src/agent_runner/github/rebase.py`), which moves a rebased branch from exactly the commit it names ([ADR-370](370-github-quota.md)); it opens and readies nothing.
   A `web.request` may not send it: `ready_shapes.WEB_MUTATIONS` is a list of its own.
   No other module of `src/agent_runner` sends a GraphQL mutation (a test reads every text constant that is a mutation document and keeps the allowlist equal to the fields they name).
   Every top-level field of every mutation of the document must be on the list; a lexer and parser after the GraphQL specification read the fields (`graphql_fields.mutation_fields`: comments and strings are no fields, an alias is read through), and a document they cannot classify - a fragment spread at the top of a mutation, a text that does not lex, anything out of form - is refused.
   This judges only writes to a GraphQL endpoint, which is where `graphql` and `graphql_read` post (`ready_shapes.graphql_path`).
   A GraphQL endpoint is a path whose last segment in any decoded reading is `graphql` (`/graphql`, `/api/graphql`), or one still escaped after the decoding rounds; a body whose queries do not read is refused there.
   A query of `graphql_read` is classified when its text contains the word `mutation`.
   A REST body that merely contains the word `mutation` (an issue comment about mutation testing) goes out: the allowlist is no text filter, and the three names above stay refused in any text.
   Only a permit of the Ready rule lets such a write through: `ready_rule.permit` takes only a `Permit` that `ready_rule.check` returned after the rule passed, and sets, for its block, exactly the node id and `owner/name#n` of that pull request; a GraphQL write passes only when every pull request id it names is permitted.
   So every present and future path of the runner - a session's operation, auto-merge, auto-fix, the CI controller, any job - is refused unless it went through the rule; the refusal of an operation is `rights_denied` with `ready_rule=ready_not_permitted`.
   The one exception are the release pull requests the CI controller opens by a repository's release rules (its configured `releases`, such as `develop` -> `staging` and `staging` -> `main`; 16-ci-runners.md section 18.2): they get no review comments by the repositories' rules and keep their own rules (ADR-1153), so they are opened as before, not as drafts.
   The workflow `auto-release-pr.yaml` of this repository opens `staging` -> `main` ready as well (ADR-1821 section 15); it is no path of the platform, runs with the token of its workflow run and takes no draft out of draft.
   `ready_shapes.release_permit` gives a sealed permit only for a pair the repository's release rules name, from a branch of the repository itself (`Repository.release`, the pairs the controller opens); `ready_shapes.release_create` takes only such a permit and lets exactly that one REST create through, for its block.
   `AppGitHub.open_release` is the one caller, and a test keeps it so; it lets no draft leave and no other pull request open.
7. **The other writers.**
   `web.request` with a vault item never passes the rule: its formal check refuses the same shapes on any host and in every decoded reading of its path, body and query (`vaultuse.web.ready_refusal`), including `createPullRequest`, `revertPullRequest` and `markPullRequestReadyForReview` named in any text.
   A GitHub GraphQL endpoint (`ready_shapes.github_graphql`) is the host `api.github.com` with the path `/graphql`, or any host with the path `/api/graphql`, a GitHub Enterprise server's GraphQL path, in any case and any decoded, normalised reading; a path still escaped after the decoding rounds counts (fail closed).
   There it also refuses a mutation other than `convertPullRequestToDraft` (`ready_shapes.WEB_MUTATIONS`, `ready_shapes.web_mutation`), fail closed.
   It refuses a body whose decoded texts do not read to the end (escapes left after the decoding rounds, JSON nested too deep or with a key twice), and a body that does not parse as strict JSON (`label_names.load`) or nests deeper than `label_names.MAX_DEPTH`.
   It parses every query text of the body (`graphql_fields.mutation_fields`), whatever its raw text names, so a keyword in JSON escapes is read too, and refuses a query text that names another mutation field or cannot be classified; a query text the parser reads as queries only passes.
   It also refuses the word `mutation` in a text outside its body's query texts, and a body whose queries do not read (Review 2 at `acc9a178` found a mutation that passed behind a variable still escaped after the decoding rounds).
   On every other host and path only the three names `createPullRequest`, `revertPullRequest` and `markPullRequestReadyForReview` are refused, in any text and any reading: another service's GraphQL API such as Linear's `/graphql`, and every REST write, also to GitHub's API.
   So Linear's `commentCreate` goes out, an issue comment about mutation testing goes out, and the REST checks of pull request paths are unchanged.
   The three names are also judged on the decoded strings and keys of a parsed body, on any host and path, so JSON escapes cannot hide them (`ready_shapes.web_body`, Review 2 at `ce0262a7`).
   On any GraphQL path of any host (`ready_shapes.graphql_path`, also `<api>/graphql` of a configured API that `github_graphql` does not know) a body that does not parse as strict JSON or whose decoded texts do not read to the end is refused, fail closed.
   A body nested too deep to parse, or deeper than `label_names.MAX_DEPTH`, is refused on any path, never raised out of the formal check.
   A body of another path that is no JSON, such as a form, is judged as before.
   The client keeps the allowlist on every GraphQL path (point 6): it talks only to GitHub.
   The hub's read-only reader of the core pull requests (`agent_hub.pulls.github_app`) refuses a query that names the mutation.
   The Ready step of auto-merge (ADR-695, `automerge.ready`, owner decision of 2026-12-14) marks a finished draft ready with the merge account when the hub orders it; the hub's order is no permit: the device runs this rule itself on the head it read (`ready_rule.check`) and sends the mutation only under the rule's permit (`ready_rule.permit`), as `pull_update.ready` does.
   A refusal sends nothing and tells the task `ready_refused` with `ready_rule=<code>` (`automerge.READY_REFUSED`), not the merge account's rights (`not_ready`).
   The A38 guard of the repositories that install it (`agent_cli.pr_lifecycle`, running on GitHub Actions with its own token) is the one that owns Ready there (point 2), and is not changed.
8. **Outside the platform, outside this block.**
   Two writers of Ready are no path of the platform and so outside this decision: the A38 guard (`agent_cli.pr_lifecycle`, point 7) and the local coordinator of the agent tool in its mode without A38 (`agent_cli.coordinator_github`, `gh pr ready`), which runs on a person's own computer with that person's own `gh` sign-in.
   No runner, hub, guest or tool path of agent.dfx.swiss imports or runs either of them; a person's own Ready on GitHub is a person's step, as `docs/a38.md` point 1 says.
9. **What stays on the device** (rule E-76, [ADR-820](820-a-device-decides-nothing.md) section 3).
   The rule is the operation's own check, as the review rule and the text rule of `github.merge` are; `docs/platform/runner-logic-inventory.md` records the modules.
10. **No feature switch.**
    This is a fix of the enforcement of an existing rule ([KONZEPT E-80](../KONZEPT.md#e-80) point 3, `docs/a38.md` point 1).

## Consequences

- A session that asks for Ready without both reviews of the head gets the code and the missing review, and stays a draft.
- On this repository, whose trusted `.github/pr-guard.json` sets `lifecycle.auto_ready`, the platform never marks a pull request ready; a person does, as `docs/a38.md` point 1 says.
  Superseded by [ADR-1905](1905-an-authorized-agent-marks-ready-and-asks-the-hub-to-merge.md) (2026-12-21): the authoring session marks it ready once both reviews name its head.
- A pull request opened as ready by a person on GitHub passes no check of the platform; the merge rules of ADR-1153 still hold for it.
- The head can still move in the moment between the executor's check and the mutation: GitHub's mutation takes no expected head, so that window of a few milliseconds stays open.

## Amendment (2026-12-24): Review 2 follows the merge

- While the hub's switch `hub_self_merge` is on, Review 2 follows the merge where the organization's setting says so, as for `develop` of DFXswiss/agent ([ADR-1153](1153-a-merge-never-waives-review-2-or-its-fixes.md), amendments of 2026-12-24 and 2026-12-26; `agent_hub.automerge.mergerules`).
- For such a pull request the rule of this decision asks for a valid Review 1 of exactly the current head alone (`agent_hub.operations.readying.refusal_of`, `Assessment.review2_after`); Review 2 of that head still runs, and what it finds after the merge goes into a follow-up pull request.
  Since 2026-12-30 the same holds for a pull request an admin released, itself or through its task, to merge after Review 1 (ADR-1153, amendment of 2026-12-30).
  Since 2026-12-27 a Review 2 that already recorded a merge blocker at the head refuses Ready there too (`review2_defects`; ADR-1153, amendment of 2026-12-27).
- The session rules say so only while the switch is on (`images/harness/RULES.md`, the block of `hub_self_merge`); every other pull request keeps both reviews as above.
- Since 2026-12-26 the hub takes only an admin's draft out of draft by its own decision ([ADR-695](695-auto-merge-per-task-and-pull-request.md), addendum of 2026-12-26); a Ready a session asks for is decided by this rule for everybody, as before.

## Amendment (2026-12-28): a person's own Ready

- Decision 8 left a person's own Ready to GitHub's page; since [ADR-3726](3726-what-a-person-may-do-on-github-works-on-the-platform.md) (rule [E-102](../KONZEPT.md#e-102)) the person gives it on the platform as well.
- The person's own GitHub account marks the pull request ready with the device request `github.person_act`, which only the central executor carries out; GitHub judges the right at the write.
- A missing Review 1 or Review 2 (`review1_missing`, `review2_missing`) is a condition the person names, and the audit row `pr.person_act` keeps it.
- "No path of the platform" in decisions 1 and 6 therefore means every path of a session, a job and the hub itself; for them the rule and its refusals stay as they are.
