# ADR-1193: A head that only merges the base or only changes Markdown gets one reduced review

Status: Accepted (2026-12-14; order of the task owner).
Amends the A38 review rules of `docs/a38.md` ("Review completion", "Reduced review of a later head").
Section 4 amended 2026-12-19 by the owner's correction (ADR-497, amendment of that day): the merge restriction it put into the harness is deleted.
Status of 2026-12-21 ([ADR-1932](1932-the-minimum-runner-version-rises-for-vm-operation-only.md), WP-29c): `agent_runner.github.review_rule` is no longer the review rule of `github.merge`; the hub's merge executor judges the reviews of exactly the pinned head and refuses a head without its own Review 2 with its own reason (`review2`).
The device code `review_rule=review_head_mismatch` of the addendum of 2026-12-15 remains only for the device's auto-merge attempt until #1938 (WP-29a) and for runners of version 6 or of version 7 before WP-29c.
Amended on 2026-12-26 by [ADR-2930](2930-a-review-stays-valid-when-the-head-only-takes-develop-in.md): where the reviews are records, a head that only takes the base branch in keeps both of them without a reduced review once the hub proved the own change the same.
Since 2026-12-27 that holds too when the merge conflicted in nothing but Markdown and CSV files, and at a head whose own commits change nothing but CSV files ([ADR-3560](3560-csv-files-are-no-change-and-a-markdown-conflict-keeps-the-reviews.md)).

- [KONZEPT](../KONZEPT.md): [E-76](../KONZEPT.md#e-76)
- Deviates from DESIGN.md: no
- Summary: A head whose own line since the last reviewed head holds only merges of the base branch (and Markdown-only commits) gets one reduced review of what the merges changed in the pull request's files and in the files they import, posted as the Review 1 comment of that head; the guard then keeps the Review 2 of the earlier head valid.
  A Markdown-only head keeps both reviews as before and needs only that one pass for its CI.
  The guard classifies the head from the commits (`agent_cli.a38_head_class`), never from a claim of the session; `agent a38 review-scope` writes the reviewer's start text with the same classifier.

(Numbered after its pull request, `adr/README.md`.)

## Context

A measurement of 159 merged pull requests of this repository (#940 to #1182, 2026-12-10 to 2026-12-14) found 224 later reviewed heads.
39 of them (17.4 %) were a merge of `develop` with no change of their own, and each got a full Review 1 and a full Review 2 of the whole pull request: on 30 nothing was found, on 9 something was (Review 1 needed a second pass on 6, Review 2 reported defects on 3).
19 later heads changed Markdown only.
726 of 753 recorded reviewer prompts were the same full-review start text, and none handed over the earlier verdict or the difference since the last reviewed head.

Why the merges happen, from the git history of the same window (394 merges of `develop` into the branches of 86 of these pull requests, `git merge-tree` of the two parents):

- 336 (85 %) took in a `develop` that conflicted with the branch: the merge was required.
- 8 renamed or re-stamped migrations against `develop` (ADR-386, ADR-504): required.
- 50 merged a `develop` that merged cleanly; their messages name a fix the branch needed from `develop` in a few cases (a type-check fix, a test, a stacked pull request, the Markdown layout fix) and no reason in about 40.
- `develop` requires no up-to-date branch (its ruleset holds only deletion, non-fast-forward and the pull request rule), and the branch keeper merged a clean base only for migration numbers (ADR-352 amendment of 2026-12-02, ADR-497); since ADR-1316 P9a (#1965) no platform commit merges the base into a task branch.

The one text of the platform that invites a merge without need was the harness's description of `github.merge_base`, "bring a pull request up to date with its base".

## Decision

### 1. The class of a head

`agent_cli.a38_head_class.classify` compares a head with a reviewed head of the same pull request, from the commits alone:

- `markdown`: every file changed between them ends with `.md` (the rule A38 already applied to a review declaration).
- `merge`: walking the head's first-parent line back to the reviewed head (at most 20 commits), every commit is either a merge whose second parent is in the base commit and that changed no file the branch had not changed before it, or a commit that changes only `.md` files.
  "Changed no file the branch had not changed" is checked as: the files the merge differs in from its second parent are a subset of the files the branch changed from its merge base with that parent.
  The only content of its own such a merge may carry is the resolution of a file both sides changed, which the reduced review reads.
- `full`: everything else, and every fact that cannot be read or may be cut (a compare list of 300 files on the head's own line, a missing commit): fail closed.

The list of all files changed since the reviewed head also holds everything a merge brought from the base and may be cut at 300 files; then the Markdown test is skipped and the walk decides, whose compares are bounded by the pull request's own files.

The classifier is one function with two readers: the GitHub REST API (the guard, the approval gate of agent.dfx.swiss) and a local clone (the start text).
The auto-merge classes of `.github/auto-merge.json` (ADR-695 addendum of 2026-12-14) classify a whole pull request for a merge without a person and their Markdown class covers four directories only; a head is classified with the A38 Markdown rule (`readme_only.is_markdown_path`, every `.md`), which `docs/a38.md` already used for a later head.

### 2. What the guard accepts

- A first-run comment (Review 1) still names exactly the head for a `merge` head: it is the reduced review, and it is also the comment that starts the light checks of the head (ADR-902), so nothing changes for the CI gate.
- A second-run comment (Review 2) of an earlier head covers a `merge` head when the selected first run names exactly that head and the classifier says `merge` for the earlier head; otherwise the earlier Review 2 stays stale, as before.
  The earlier head is the newest head an author's second run names that the current head contains and that is no commit of the base; a merge of the base leaves it before the base the gate judges against, so it is found among the second runs, not among the heads after that base.
  The guard reads at most five second-run heads, newest first, and classifies only that one.
  A blocking Review 2 of the earlier head keeps blocking.
- A `markdown` head keeps both comments of the earlier head, as before; its CI still needs a Review 1 comment that names it, and that comment is the one reduced pass.
- Every other head needs both full runs, as before.
- `evaluate_review_gate` applies this; the auto-merge reader (`agent_runner.github.automerge.guard_sync`) is unchanged and still asks for a Review 2 by the earlier rule.

### 3. The reviewer's start text

`agent a38 review-scope --repo <clone> --reviewed <last reviewed head> --head <head> --base-sha <base> --pr <n> --prompt <file>` prints the class and writes the start text.
The start text holds the compliance sentence the guard requires, the quality sentence, the head and the last reviewed head whose Review 1 and Review 2 stand for everything the head did not change, and the diff to read.
For `merge` that diff is what each merge changed in the files of the pull request and in the files they import directly (Python imports and relative TypeScript or JavaScript imports), and the text of the Markdown-only commits on the line; for `markdown` it is the changed text.
The files of the pull request are those it changes at the head and those the branch had changed before each merge, so a file a merge set back to the base's version is shown too.
A task with the working mode `auto_merge` still runs Review 2 in full on a `merge` head, because the auto-merge reader is unchanged (harness).
For `full` it is the full review's start text.
The harness (`images/harness/RULES.md`) tells a session to start one review subagent with that text for a `merge` or `markdown` head, and two full runs otherwise; the guard decides whether the result counts.

### 4. The merge text of the harness

From 2026-12-14 to 2026-12-19 the description of `github.merge_base` in the harness said to merge the base only when the pull request has a conflict, the platform names a migration, or the owner orders it.
The owner's correction of 2026-12-19 deleted that restriction ([ADR-497, amendment of 2026-12-19](497-a-moved-target-branch-is-never-a-reason-to-wait.md#amendment-2026-12-19-the-merge-restriction-is-deleted)): the description names no precondition, and a merge-only head keeps the reduced review of this ADR.

## Consequences

- A merge-only head costs one review pass instead of two full runs, and the merge's effect on the pull request's files is still reviewed: the 9 findings of the measurement on such heads stay reachable.
- A session that reviews a `full` head with the reduced text gets no Review 2 carried over: the guard reports the earlier Review 2 as stale, as before.
- Measurement after the merge: count per later reviewed head the class (`agent a38 review-scope` on the two heads), the review comments posted for it (one Review 1, or a Review 1 and a Review 2) and their findings; the share of full passes on `merge` and `markdown` heads should fall towards zero, and the findings on them should not fall below those of the measurement above.
- Not covered: a pull request whose own diff reaches GitHub's compare cap of 300 files stays a full review; auto-merge still waits for a Review 2 of the head itself.

## Addendum (2026-12-15): the carried Review 2 counts for Ready only

The owner's decision of [ADR-1153](1153-a-merge-never-waives-review-2-or-its-fixes.md) decision 1 ("at exactly the head being merged, a Review 1 comment and a Review 2 comment exist, both name that head") takes precedence for every merge.
The Review 2 that section 2 carries over a `merge` head counts for Ready (the guard's status) only, never for `github.merge` or auto-merge: their review rule (`agent_runner.github.review_rule`, `automerge.guard_sync`) does not apply `_reduced_review_cover`.
A head that only merged the base therefore needs a Review 1 and a Review 2 that both name it before it is merged; without that Review 2 the merge is refused with `review_rule=review_head_mismatch`.

## Addendum (2026-12-17): the hub's carry-over record of the coordinator mode

The owner decided on 2026-12-17, in his words: "macht das alles sinn? falls ja dann go" ([ADR-1468](1468-carry-over-of-reviews-in-the-coordinator-mode.md), "Owner decision of 2026-12-17").
For a task in the working mode `coordinator`, "Review 2 names exactly the merged head" also holds when the hub's carry-over record names that head: the hub proved the task's own diff unchanged against the head of a clean review (the same tree on the same merge base, or the same patch-id of the own diff against the merge base).
Such a record carries Review 1 and Review 2 over a `merge` head whose own diff did not change, so the reduced review of section 2 is not needed for it.
A `merge` head whose conflict resolution changed the own diff has another patch-id: the hub does not carry it, and it keeps the reduced review of this ADR.
Where the record counts today and where not yet is ADR-1468 sections 3 and 6.

## Addendum (2026-12-18): the merge diff of the start text is the resolution

On 2026-12-17 the start text of the `merge` head `4494a8e` of DFXswiss/agent#1480 was 98,744 bytes: about 97 KB of it was the base's own changes in the 14 files of the pull request, which their own pull requests had reviewed, while the merge resolved 8 hunks in 4 files itself; the reviewer ran a full review instead.
Section 3's diff for `merge` is therefore now only what each merge resolved itself, `git show --remerge-diff <merge>` (the merge against git's automatic merge of its parents), plus the text of the Markdown-only commits.
The start text names each file the base changed in the files of section 3 with its added and removed lines and the command to read it, so the reviewer still reads it where the pull request's code or the resolution depends on it.
A git without `--remerge-diff` (before 2.36) keeps the earlier, complete diff.
The class, the guard and what counts as a review do not change.

## Amendment (2026-12-26): the reduced review while the review records decide

While the review records decide, a head whose line holds nothing but merges of the base gets Review 1 and Review 2 each as a reduced review of the conflict resolutions, given as a record of that run ([ADR-3099](3099-the-review-of-a-conflict-resolution-reads-only-the-resolution.md)).
A Markdown commit on that line makes the review the full one there; for review comments this ADR stays as it is.
